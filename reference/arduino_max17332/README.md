# Arduino_MAX17332 (reference copy)

Unmodified copies of `src/MAX17332.h`, `src/MAX17332.cpp`, two examples and the
licence from https://github.com/arduino-libraries/Arduino_MAX17332
(version 1.0.1, commit `0e8a5af3afe96476a18533b40544d65e1a8b4afd`, 2024-04-23).
Copyright (c) 2023 Arduino SA, licensed under MPL-2.0 (see `LICENSE`).

Kept for reference only: LogMon does not compile or link this code. Known
upstream quirk: `readTemp()` multiplies the unsigned word instead of the signed
value; LogMon decodes the temperature as signed.
The library also contains NVM/shadow-RAM write routines. LogMon never calls
anything like them.
