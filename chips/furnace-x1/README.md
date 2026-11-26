# FURNACE-X1 (Gen-1 (v3.0))

[English](README.md) · [简体中文](README.zh-CN.md) · [Family Home](../../README.md) · [**Full Engineering Report (`REPORT.pdf`)**](REPORT.pdf)

## Overview

Wide-beat streaming CRC-32C & DMA offload · Parallel linear beat/tail CRC pipelines, packet accumulator & DDR4 mailbox.

This directory contains the **Vulcan 3.0 full-shell silicon release** of `FURNACE-X1`, verified end-to-end through cycle-accurate simulation, negative-control mutation testing, matched `AMD EPYC 7662` CPU and `NVIDIA Tesla V100` GPU benchmarking, 4-corner full-shell Quartus Prime 17.1 static timing closure on Intel Arria 10 GX (`10AX115N3F40E2SG`), and physical PCIe Gen3x8 + DDR4-2133 hardware-in-the-loop (`board_hil`) execution.

## Physical Silicon Signoff Summary

| Metric | Verified Full-Shell Result |
| :--- | :--- |
| **Target FPGA Device** | Intel Arria 10 GX `10AX115N3F40E2SG` |
| **Platform Integration Scope** | Full PCIe Gen3x8 + DDR4-2133 Platform Shell (All 95 Active Clocks Closed) |
| **Core Clock STA (`100 MHz` Target)** | **`126.37 MHz`** (`WNS +2.087 ns`, `WHS +0.012 ns`) |
| **PCIe / DDR4 Clock Closure** | PCIe `coreclkout`: **`276.17 MHz`** · DDR4 `usr_clk`: **`299.58 MHz`** |
| **Whole-Shell Resource Utilization** | `53,787 / 427,200 ( 13 % ) ALMs` · `1 / 1,518 ( < 1 % ) DSPs` · `174 / 2,713 ( 6 % ) M20K` |
| **Physical Board HIL (`PCIe Gen3x8 + DDR4`)** | **PASSED** (`rpd_sha256: 35b0dd44d6e83cb3…`) |

## Directory Contents

- [`REPORT.pdf`](REPORT.pdf) — Complete engineering report (architecture, RTL design, verification matrix, 4-corner STA, physical HIL, and matched CPU/GPU benchmarks)
- [`rtl/`](rtl/) — Synthesizable SystemVerilog RTL and timing constraints (`11` files: `furnace_core_access.sv`, `furnace_crc_beat_pipeline.sv`, `furnace_crc_linear.sv`, `furnace_crc_output_stage.sv`, `furnace_crc_packet_accumulator.sv`, `furnace_crc_tail_pipeline.sv`, `furnace_ddr_mailbox.sv`, `furnace_dma32.sv`, `furnace_x1_top.sv`, `vulcan_role.sdc`, `vulcan_role.sv`)
- [`tests/`](tests/) — Verification testbenches, reference models, and matched CPU/GPU benchmark harnesses (`14` files)
- [`evidence/`](evidence/) — Public post-fit STA ([`quartus-sta-summary.json`](evidence/quartus-sta-summary.json)) and physical board HIL ([`board-hil-summary.json`](evidence/board-hil-summary.json)) receipts
