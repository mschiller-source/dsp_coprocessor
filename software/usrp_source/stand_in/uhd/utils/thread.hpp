/* Copyright (c) 2026, Matthew Schiller
 * SPDX-License-Identifier: BSD-2-Clause
 *
 * See ../usrp/multi_usrp.hpp
 */
#ifndef STAND_IN_UHD_THREAD_HPP
#define STAND_IN_UHD_THREAD_HPP

namespace uhd {
bool set_thread_priority_safe(float priority, bool realtime);
}

#endif
