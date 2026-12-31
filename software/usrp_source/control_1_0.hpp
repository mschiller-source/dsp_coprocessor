/* Copyright (c) 2026, Matthew Schiller
 * SPDX-License-Identifier: BSD-2-Clause
 *
 * Lets other programs on this computer change the settings of the radio while samples come, over a Unix socket. README.md describes the lines on it
 *
 * All of this is in a thread of its own, which never waits for one client. The thread that takes the samples only asks wants() at each packet:
 *
 *     control_socket control(path);
 *     control.begin(state, set_gain, clock, look, others);         from now on there are answers
 *     for (;;) {
 *         if (control.wants()) {
 *             const change_of_radio change = control.take();
 *             ... control.done(state) when the new samples flow, or control.refused(state, why) ...
 *         }
 *         ... the next packet ...
 *     }
 *
 * Nothing here knows UHD, so any program with a radio can use it.
 */
#ifndef CONTROL_1_0_HPP
#define CONTROL_1_0_HPP

#include <sys/types.h>

#include <atomic>
#include <chrono>
#include <cmath>
#include <cstddef>
#include <cstdint>
#include <functional>
#include <list>
#include <map>
#include <mutex>
#include <optional>
#include <string>
#include <thread>

/* What the radio does about its oscillator, which is a bit too fast or too slow: nothing, what its GPS receiver measures, or a value that stays */
enum class correction_mode { off, gps, fixed };

/* What can be changed */
struct radio_settings {
    static constexpr size_t number_of_bands = 3;
    bool bands = false;                     /* the mode: three bands, or one wide stream */
    double center = 0;                      /* Hz */
    double band[number_of_bands] = {};      /* Hz: their centers. Without the mode `bands`, where they would be */
    double gain = 0;                        /* dB */
    correction_mode correct = correction_mode::off;     /* for the bands. Without them it is what comes when they come back */
    bool power_saving = false;              /* Parts of the FPGA stand still while they have nothing to do. For the wide stream too */
};

/* And everything else that somebody wants to know about it */
struct radio_state : radio_settings {
    double rate = 0;                        /* of the wide stream */
    double least_gain = 0, most_gain = 0, least_center = 0, most_center = 0;
    double most_away[number_of_bands] = {}; /* Hz: so far a band may be from the center */
    uint32_t bits = 0;                      /* over USB */
    std::string antenna;
    std::string no_bands;                   /* why the mode `bands` is not possible, or nothing */
    double most_ppm = 0;                    /* so wrong the oscillator may be for the correction of its clock */
    std::optional<bool> correct_there;      /* Whether this radio can correct its clock. Nothing if it did not say what its image can do */
    std::optional<bool> power_saving_there; /* The same for power saving */
    uint64_t number = 0;                    /* how often rings were made */
};

struct change_of_radio {
    radio_settings from, to;
    double ppm = NAN;                       /* how wrong the oscillator is, if the correction has to begin with that. Negative: too slow */
    int64_t seconds = 0;                    /* of GPS that this comes from. 0: somebody has said it */
};

/* The correction of the clock, which goes on changing by itself */
struct clock_state {
    double ppm = 0;                         /* that are in use, or will be with the bands. Only if there is a correction */
    int64_t seconds = 0;                    /* of GPS that they come from. 0: somebody has only said them, or nobody knows more yet */
    bool fast = false;                      /* With GPS there are two gears. The fast one is still on its way to the value */
    double known_ppm = NAN;                 /* what GPS has said about the oscillator, also if nothing is corrected. NAN: nothing yet */
    int64_t known_seconds = 0;              /* that this comes from */
};

/* What the image in the FPGA of the radio can do */
struct image_abilities {
    std::optional<bool> correct_there, power_saving_there;  /* as in radio_state */
    std::string why_not;                    /* why what was asked for is not possible, or nothing */
};

class control_socket {
public:
    /* An old file of a program that was killed is replaced. std::runtime_error if a program listens there, or if it does not work */
    explicit control_socket(const std::string &path);
    /* Whoever still waits for an answer hears that the program ends. The file is gone then */
    ~control_socket();
    control_socket(const control_socket &) = delete;
    control_socket &operator=(const control_socket &) = delete;

    /* set_gain and clock are called by the thread of the socket, as the samples do not have to stop for that. The first one returns the gain that the radio has
     * made of it. The second one must not wait for anything. look finds out if the radio can do what these settings say about the correction of its clock and about
     * power saving. It is only called when somebody switches one of them on. others: more requests of one word, and what makes the answers to them, each one line.
     * That must not wait either */
    using requests = std::map<std::string, std::function<std::string()>>;
    void begin(const radio_state &now, std::function<double(double)> set_gain, std::function<clock_state()> clock,
               std::function<image_abilities(const radio_settings &)> look, requests others = {});

    /* For the thread that takes the samples. The first one costs nothing. The others wait for the thread of the socket, but only while it copies numbers */
    bool wants() const { return wish.load(std::memory_order_acquire); }
    change_of_radio take();
    void done(const radio_state &now) { answer(now, ""); }
    void refused(const radio_state &now, const std::string &why) { answer(now, why.empty() ? "the radio has refused it" : why); }

private:
    struct client {
        int socket;
        std::string in, out;                /* lines that have come, and answers that were not taken yet */
        std::chrono::steady_clock::time_point heard;
        bool waits = false;                 /* for the answer to a change */
        bool over = false;                  /* nothing more comes from it */
    };

    const std::string path;
    dev_t device = 0;                       /* of the file, to see if it is still ours */
    ino_t inode = 0;
    int listener = -1, bell = -1;           /* bell: wakes the thread */
    std::thread thread;
    std::atomic<bool> wish{false};

    std::mutex mutex;                       /* for these. Nobody has it while something takes time */
    bool ends = false, answered = false;
    change_of_radio change;
    radio_state after;
    std::string why_not;

    /* Only for the thread */
    std::list<client> clients;
    radio_state state;
    std::function<double(double)> gain_setter;
    std::function<clock_state()> clock_reader;
    std::function<image_abilities(const radio_settings &)> image_looker;
    requests more;
    bool busy = false;                      /* a change is on its way */

    void listen_there();
    void close_all();
    void answer(const radio_state &now, const std::string &why);
    void ring() const;
    void work();
    void wait();
    void accept_one();
    static void read_from(client &from);
    static bool write_to(client &to);
    bool hear_answer();
    void serve();
    std::string handle(client &from, const std::string &line);
    std::string set(client &from, const std::string &line);
    std::string tell() const;
};

#endif
