/* Copyright (c) 2026, Matthew Schiller
 * SPDX-License-Identifier: BSD-2-Clause
 *
 * See control_1_0.hpp
 */
#include "control_1_0.hpp"

#include <poll.h>
#include <pthread.h>
#include <sys/eventfd.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <unistd.h>

#include <algorithm>
#include <cerrno>
#include <cmath>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <iterator>
#include <set>
#include <sstream>
#include <stdexcept>
#include <utility>
#include <vector>

extern "C" {
#include "../sample_ring/sample_ring_1_0.h"
}

namespace {

constexpr size_t longest = 1000;        /* bytes in a line, with its end */
constexpr size_t enough = 4000;         /* bytes of answers that a client has not read: then it gets no more */
constexpr size_t most_clients = 16;     /* The next one takes the place of the one that was silent for the longest time */

std::runtime_error problem_with(const std::string &path) {
    return std::runtime_error("cannot make the control socket " + path + ": " + std::strerror(errno));
}

/* Of what somebody else has written, for one line on a screen */
std::string printable(std::string text, size_t most) {
    for (char &character : text)
        character = static_cast<unsigned char>(character) < ' ' || character == 0x7F ? ' ' : character;
    text.erase(text.find_last_not_of(' ') + 1);
    return text.size() > most ? text.substr(0, most) + "..." : text;
}

std::string error(const std::string &text) {
    return "error " + printable(text, longest - 20);
}

/* 1582.5e6 is also good, but nothing that only C takes for a number, such as 0x5E or nan */
bool read_number(const std::string &text, double &value) {
    if (text.empty() || text.find_first_not_of("0123456789+-.eE") != std::string::npos)
        return false;
    char *end;
    value = std::strtod(text.c_str(), &end);
    return !*end && std::isfinite(value);
}

std::string whole(double value) {
    char result[64];
    std::snprintf(result, sizeof result, "%.0f", value);
    return result;
}

std::string short_number(double value) {
    char result[64];
    std::snprintf(result, sizeof result, "%.10g", value);
    return result;
}

bool has_line(const std::string &text) {
    return text.find('\n') != std::string::npos;
}

struct named_mode {
    const char *name;
    correction_mode mode;
};
constexpr named_mode correction_modes[] = {{"off", correction_mode::off}, {"gps", correction_mode::gps}, {"fixed", correction_mode::fixed}};

/* last: between the last two */
std::string joined(const std::vector<uint32_t> &connectors, const std::string &between, const std::string &last) {
    std::string result;
    for (size_t n = 0; n < connectors.size(); n++)
        result += (!n ? "" : n + 1 < connectors.size() ? between : last) + sample_ring_connector_name(connectors[n]);
    return result;
}

bool takes_bands_from_b(const radio_settings &what) {
    return what.bands && sample_ring_connector_name(what.connector)[0] == 'B';
}

}  // namespace

std::vector<uint32_t> all_connectors() {
    std::vector<uint32_t> result;
    for (uint32_t number = 1; sample_ring_connector_name(number); number++)
        result.push_back(number);
    return result;
}

uint32_t connector_called(const std::string &name) {
    for (const uint32_t number : all_connectors())
        if (name == sample_ring_connector_name(number))
            return number;
    return 0;
}

std::string names_of(const std::vector<uint32_t> &connectors) {
    return joined(connectors, ", ", " and ");
}

std::string no_connector(uint32_t connector, const std::vector<uint32_t> &there) {
    return std::string("this radio has no connector ") + sample_ring_connector_name(connector) + ". It has " + (there.empty() ? "none of those here" : names_of(there));
}

control_socket::control_socket(const std::string &where) : path(where) {
    try {
        bell = eventfd(0, EFD_NONBLOCK | EFD_CLOEXEC);
        if (bell < 0)
            throw problem_with(path);
        listen_there();
    } catch (...) {
        close_all();
        throw;
    }
}

control_socket::~control_socket() {
    {
        const std::lock_guard<std::mutex> lock(mutex);
        ends = true;
    }
    ring();
    if (thread.joinable())
        thread.join();
    close_all();
}

void control_socket::listen_there() {
    sockaddr_un address = {};
    address.sun_family = AF_UNIX;
    if (path.size() >= sizeof address.sun_path)
        throw std::runtime_error("the name of the control socket is too long: " + path);
    std::memcpy(address.sun_path, path.c_str(), path.size());
    const auto *place = reinterpret_cast<const sockaddr *>(&address);
    struct stat info;
    if (!lstat(path.c_str(), &info)) {
        if (!S_ISSOCK(info.st_mode))
            throw std::runtime_error(path + " is there already, and is no socket");
        /* Nobody answers at the file of a program that was killed */
        const int probe = socket(AF_UNIX, SOCK_STREAM | SOCK_NONBLOCK | SOCK_CLOEXEC, 0);
        const bool dead = probe >= 0 && connect(probe, place, sizeof address) < 0 && errno == ECONNREFUSED;
        if (probe >= 0)
            close(probe);
        if (!dead)
            throw std::runtime_error("another program has the control socket " + path);
        (void)unlink(path.c_str());
    }
    listener = socket(AF_UNIX, SOCK_STREAM | SOCK_NONBLOCK | SOCK_CLOEXEC, 0);
    if (listener < 0 || bind(listener, place, sizeof address) < 0)
        throw problem_with(path);
    if (!lstat(path.c_str(), &info)) {
        device = info.st_dev;
        inode = info.st_ino;
    }
    /* Before listen() nobody can connect, so there is no moment in which others than its owner could */
    if (chmod(path.c_str(), 0600) < 0 || listen(listener, most_clients) < 0)
        throw problem_with(path);
}

void control_socket::close_all() {
    struct stat info;
    if (inode && !lstat(path.c_str(), &info) && info.st_dev == device && info.st_ino == inode)
        (void)unlink(path.c_str());
    for (const int file : {listener, bell})
        if (file >= 0)
            close(file);
}

void control_socket::begin(const radio_state &now, std::function<double(double)> set_gain, std::function<clock_state()> clock,
                           std::function<image_abilities(const radio_settings &)> look, requests others) {
    state = now;
    gain_setter = std::move(set_gain);
    clock_reader = std::move(clock);
    image_looker = std::move(look);
    more = std::move(others);
    thread = std::thread([this] { work(); });
}

change_of_radio control_socket::take() {
    const std::lock_guard<std::mutex> lock(mutex);
    wish.store(false, std::memory_order_release);
    return change;
}

void control_socket::answer(const radio_state &now, const std::string &why) {
    {
        const std::lock_guard<std::mutex> lock(mutex);
        after = now;
        why_not = why;
        answered = true;
    }
    ring();
}

/* Never waits: the file only counts */
void control_socket::ring() const {
    const uint64_t one = 1;
    (void)!write(bell, &one, sizeof one);
}

/* ------------------------------------------------------------ the thread ------------------------------------------------------------ */

void control_socket::work() {
    const sched_param ordinary = {};    /* It would have the priority of the samples */
    pthread_setschedparam(pthread_self(), SCHED_OTHER, &ordinary);
    try {
        do {
            serve();
            wait();
        } while (!hear_answer());
    } catch (const std::exception &what) {
        std::fprintf(stderr, "usrp_source: nothing more over the control socket: %s\n", what.what());
    }
    for (client &one : clients) {
        if (one.waits || has_line(one.in))
            one.out += error("the program with the radio ends") + '\n';
        (void)write_to(one);
        close(one.socket);
    }
    clients.clear();
}

/* Until something happens. What has come is in the clients then */
void control_socket::wait() {
    std::vector<pollfd> places = {{bell, POLLIN, 0}, {listener, POLLIN, 0}};
    for (const client &one : clients) {
        const int events = (!one.over && one.in.size() < longest ? POLLIN : 0) | (one.out.empty() ? 0 : POLLOUT);
        /* One that has gone would be reported again and again, also if nobody asks for it. So it is not in the list as long as nothing can be done */
        places.push_back({events ? one.socket : -1, static_cast<short>(events), 0});
    }
    while (poll(places.data(), places.size(), -1) < 0)
        if (errno != EINTR)
            throw std::runtime_error(std::strerror(errno));
    auto place = places.begin() + 2;
    for (client &one : clients)
        if ((place++)->revents & (POLLIN | POLLHUP | POLLERR))
            read_from(one);
    if (places[1].revents)
        accept_one();
}

void control_socket::accept_one() {
    const int socket = accept4(listener, nullptr, nullptr, SOCK_NONBLOCK | SOCK_CLOEXEC);
    if (socket < 0) {
        if (errno == EMFILE || errno == ENFILE || errno == ENOBUFS || errno == ENOMEM)
            std::this_thread::sleep_for(std::chrono::milliseconds(100)); /* It still waits there, and poll() would say so at once */
        return;
    }
    if (clients.size() >= most_clients) {
        const auto silent = std::min_element(clients.begin(), clients.end(), [](const client &a, const client &b) {
            return a.waits != b.waits ? b.waits : a.heard < b.heard;
        });
        close(silent->socket);
        clients.erase(silent);
    }
    clients.push_back({socket, "", "", std::chrono::steady_clock::now()});
}

void control_socket::read_from(client &from) {
    char bytes[longest];
    if (from.over || from.in.size() >= longest)
        return;
    const ssize_t got = recv(from.socket, bytes, longest - from.in.size(), 0);
    if (got > 0) {
        from.in.append(bytes, static_cast<size_t>(got));
        from.heard = std::chrono::steady_clock::now();
    } else if (!got || (errno != EAGAIN && errno != EINTR)) {
        from.over = true;
    }
}

/* What it takes now. The rest comes later. false if it has gone */
bool control_socket::write_to(client &to) {
    while (!to.out.empty()) {
        const ssize_t done = send(to.socket, to.out.data(), to.out.size(), MSG_NOSIGNAL | MSG_DONTWAIT);
        if (done < 0)
            return errno == EAGAIN || errno == EINTR;
        to.out.erase(0, static_cast<size_t>(done));
    }
    return true;
}

/* Whether the program ends */
bool control_socket::hear_answer() {
    std::string why;
    uint64_t count;
    (void)!read(bell, &count, sizeof count);
    {
        const std::lock_guard<std::mutex> lock(mutex);
        if (ends)
            return true;
        if (!answered)
            return false;
        answered = false;
        state = after;
        why = why_not;
    }
    busy = false;
    const auto asker = std::find_if(clients.begin(), clients.end(), [](const client &one) { return one.waits; });
    if (asker == clients.end())
        return false; /* It has gone. The change counts all the same */
    asker->waits = false;
    asker->out += (why.empty() ? tell() : error(why)) + '\n';
    clients.splice(clients.end(), clients, asker); /* Others that want something come first now */
    return false;
}

/* All whole lines that can have an answer now */
void control_socket::serve() {
    for (auto one = clients.begin(); one != clients.end();) {
        for (size_t end; !one->waits && one->out.size() < enough && (end = one->in.find('\n')) != std::string::npos;) {
            std::string line = one->in.substr(0, end);
            if (busy && !line.compare(0, 3, "set"))
                break; /* One change after the other */
            one->in.erase(0, end + 1);
            if (!line.empty() && line.back() == '\r')
                line.pop_back();
            const std::string said = handle(*one, line);
            if (!said.empty())
                one->out += said + '\n';
        }
        if (one->in.size() >= longest && !has_line(one->in)) {
            one->out += error("a line has at most " + std::to_string(longest) + " bytes") + '\n';
            one->in.clear();
            one->over = true;
        }
        if (!write_to(*one) || (one->over && !one->waits && one->out.empty() && !has_line(one->in))) {
            close(one->socket);
            one = clients.erase(one);
        } else {
            ++one;
        }
    }
}

/* The answer, or nothing if it comes later */
std::string control_socket::handle(client &from, const std::string &line) {
    if (line == "state")
        return tell();
    if (line == "set" || !line.compare(0, 4, "set "))
        return set(from, line.substr(3));
    const auto other = more.find(line);
    if (other != more.end())
        return other->second();
    std::string known = "this is neither state nor set KEY=VALUE [KEY=VALUE ...]";
    for (const auto &one : more)
        known += " nor " + one.first;
    return error(known);
}

std::string control_socket::set(client &from, const std::string &line) {
    radio_settings to = state;
    double ppm = NAN;
    int64_t seconds = 0;
    std::set<std::string> given;
    std::istringstream words(line);
    for (std::string word; words >> word;) {
        const size_t equal = word.find('=');
        const std::string key = word.substr(0, equal), value = equal == std::string::npos ? "" : word.substr(equal + 1);
        const int band = key.size() == 5 && !key.compare(0, 4, "band") ? key[4] - '0' : -1;
        double *const place = key == "center" ? &to.center : key == "gain" ? &to.gain : key == "ppm" ? &ppm : band >= 0 && band < 3 ? &to.band[band] : nullptr;
        if (!place && key != "mode" && key != "connector" && key != "correct" && key != "power_saving")
            return error(printable(key, 40) + " cannot be set. What can be: mode, center, band0, band1, band2, gain, connector, correct, ppm and power_saving");
        if (!given.insert(key).second)
            return error(key + " is there more than once");
        if (key == "correct") {
            const auto *const one = std::find_if(std::begin(correction_modes), std::end(correction_modes), [&](const named_mode &each) { return value == each.name; });
            if (one == std::end(correction_modes))
                return error("correct is off, gps or fixed, and not " + printable(value, 40));
            to.correct = one->mode;
        } else if (key == "power_saving") {
            if (value != "on" && value != "off")
                return error("power_saving is on or off, and not " + printable(value, 40));
            to.power_saving = value == "on";
        } else if (key == "connector") {
            to.connector = connector_called(value);
            if (!to.connector)
                return error("connector is one of " + names_of(all_connectors()) + ", and not " + printable(value, 40));
        } else if (!place) {
            if (value != "bands" && value != "wide")
                return error("mode is bands or wide, and not " + printable(value, 40));
            to.bands = value == "bands";
        } else if (!read_number(value, *place)) {
            return error(printable(value, 40) + " is no number for " + key);
        } else if (key != "gain" && key != "ppm") {
            *place = std::round(*place);
        }
    }
    if (given.empty())
        return error("nothing to set");
    if (to.center < state.least_center || to.center > state.most_center)
        return error("the radio can have its center from " + whole(state.least_center) + " to " + whole(state.most_center) +
                     " Hz, and not at " + whole(to.center));
    if (to.gain < state.least_gain || to.gain > state.most_gain)
        return error("the radio can have a gain from " + short_number(state.least_gain) + " to " + short_number(state.most_gain) + " dB, and not " +
                     short_number(to.gain));
    if (std::fabs(ppm) > state.most_ppm)
        return error("ppm can be from " + short_number(-state.most_ppm) + " to " + short_number(state.most_ppm) + ", and not " + short_number(ppm));
    if (given.count("ppm") && to.correct == correction_mode::off)
        return error(given.count("correct") ? "ppm does not go together with correct=off"
                                            : "ppm is for the correction of the clock, and that is off. correct=gps or correct=fixed in the same line switches it on");
    if (std::find(state.connectors.begin(), state.connectors.end(), to.connector) == state.connectors.end())
        return error(no_connector(to.connector, state.connectors));
    if (to.bands && !state.no_bands.empty())
        return error(state.no_bands);
    const clock_state clock = clock_reader();
    const bool is_fast = state.correct == correction_mode::gps && clock.fast;
    bool same = to.bands == state.bands && to.center == state.center && to.connector == state.connector && to.correct == state.correct &&
                to.power_saving == state.power_saving;
    if (!std::isnan(ppm)) { /* The fast gear is still looking for the value */
        same = same && clock.ppm == ppm && !is_fast;
    } else if (to.correct == correction_mode::fixed && state.correct != to.correct) { /* It stays as it is, or as GPS says */
        const bool in_use = state.correct == correction_mode::gps && !is_fast;
        ppm = in_use ? clock.ppm : clock.known_ppm;
        seconds = in_use ? clock.seconds : clock.known_seconds;
        if (std::isnan(ppm))
            return error("nobody knows yet how wrong the oscillator is, so correct=fixed needs a value, such as ppm=-0.73");
    }
    for (size_t n = 0; n < radio_settings::number_of_bands; n++) {
        const std::string name = "band" + std::to_string(n);
        if (!given.count(name)) /* It moves with the center */
            to.band[n] = state.band[n] - state.center + to.center;
        if (std::fabs(to.band[n] - to.center) > state.most_away[n])
            return error(name + " at " + whole(to.band[n]) + " Hz is not inside the wide stream: it can be up to " + whole(state.most_away[n]) +
                         " Hz from the center of the radio at " + whole(to.center) + " Hz");
        same = same && (!to.bands || to.band[n] == state.band[n]);
    }
    /* Before anything stops for it. The last one, as it can take some time */
    if ((to.correct != correction_mode::off && to.correct != state.correct) || (to.power_saving && !state.power_saving) ||
        (takes_bands_from_b(to) && !takes_bands_from_b(state))) {
        const image_abilities found = image_looker(to);
        state.correct_there = found.correct_there;
        state.power_saving_there = found.power_saving_there;
        state.bands_on_b_there = found.bands_on_b_there;
        if (!found.why_not.empty())
            return error(found.why_not);
    }
    if (!same) {
        {
            const std::lock_guard<std::mutex> lock(mutex);
            change = {state, to, ppm, seconds};
        }
        wish.store(true, std::memory_order_release);
        busy = from.waits = true;
        return "";
    }
    /* The samples go on */
    if (to.gain != state.gain) {
        try {
            to.gain = gain_setter(to.gain);
        } catch (const std::exception &what) {
            try {
                state.gain = gain_setter(state.gain);
            } catch (const std::exception &) { /* The first one says what is wrong */
            }
            return error(what.what());
        }
    }
    static_cast<radio_settings &>(state) = to;
    return tell();
}

std::string control_socket::tell() const {
    std::string result = std::string("ok mode=") + (state.bands ? "bands" : "wide") + " center=" + whole(state.center) + " rate=" + whole(state.rate) +
                         " gain=" + short_number(state.gain) + " least_gain=" + short_number(state.least_gain) + " most_gain=" + short_number(state.most_gain) +
                         " least_center=" + whole(state.least_center) + " most_center=" + whole(state.most_center) + " bits=" + std::to_string(state.bits) +
                         " antenna=" + state.antenna;
    for (size_t n = 0; n < radio_settings::number_of_bands; n++)
        result += " band" + std::to_string(n) + "=" + whole(state.band[n]);
    const clock_state clock = clock_reader();
    for (const named_mode &one : correction_modes)
        if (one.mode == state.correct)
            result += std::string(" correct=") + one.name;
    if (state.correct_there)
        result += *state.correct_there ? " correct_there=1" : " correct_there=0";
    if (state.correct != correction_mode::off)
        result += " ppm=" + short_number(clock.ppm) + " gear=" + (state.correct == correction_mode::fixed ? "fixed" : clock.fast ? "fast" : "slow") +
                  " gps_seconds=" + std::to_string(clock.seconds);
    if (!std::isnan(clock.known_ppm))
        result += " known_ppm=" + short_number(clock.known_ppm) + " known_seconds=" + std::to_string(clock.known_seconds);
    result += state.power_saving ? " power_saving=on" : " power_saving=off";
    if (state.power_saving_there)
        result += *state.power_saving_there ? " power_saving_there=1" : " power_saving_there=0";
    result += std::string(" connector=") + sample_ring_connector_name(state.connector) + " connectors=" + joined(state.connectors, ",", ",");
    if (state.bands_on_b_there)
        result += *state.bands_on_b_there ? " bands_on_b_there=1" : " bands_on_b_there=0";
    if (!state.connected.empty())
        result += " connected=" + state.connected;
    return result + " number=" + std::to_string(state.number) + " busy=" + (busy ? "1" : "0");
}
