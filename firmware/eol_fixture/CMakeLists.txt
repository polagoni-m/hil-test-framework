# SPDX-License-Identifier: MIT
#
# Zephyr module added to the DUT build with -DEXTRA_ZEPHYR_MODULES. It
# compiles one extra source file into the firmware image and wraps the
# plant's default-parameter function so unit-to-unit variation can be
# injected from the native_sim command line. Nothing in the firmware
# repository is changed.

if(CONFIG_EOL_FIXTURE)
  set(DUT_ROOT ${APPLICATION_SOURCE_DIR}/..)
  zephyr_library_named(eol_fixture)
  zephyr_library_sources(src/eol_fixture.c)
  zephyr_library_include_directories(
    ${APPLICATION_SOURCE_DIR}/src
    ${DUT_ROOT}/lib/motorctl/include
    ${DUT_ROOT}/sim/plant/include
  )
  zephyr_ld_options(-Wl,--wrap=plant_default_params)
endif()
