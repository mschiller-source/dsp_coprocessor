/* Copyright (c) 2026, Matthew Schiller
 * SPDX-License-Identifier: BSD-2-Clause
 *
 * See usrp/multi_usrp.hpp
 */
#ifndef STAND_IN_UHD_EXCEPTION_HPP
#define STAND_IN_UHD_EXCEPTION_HPP

#include <stdexcept>

namespace uhd {
struct exception : std::runtime_error {
    using std::runtime_error::runtime_error;
};
}  // namespace uhd

#endif
