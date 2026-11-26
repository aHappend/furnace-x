<div align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="brand/logo-dark.svg">
    <img src="brand/logo.svg" width="420" alt="Vulcan">
  </picture>
  <h1>Furnace-X · 高吞吐流式 DMA、CRC 卸载与片上互连芯片家族</h1>
  <p><strong>可综合 100 MHz+ 宽拍线速 CRC-32C 报文校验卸载与分散聚集 DMA 引擎 · Intel Arria 10 GX 全壳时序收敛与物理板级验证</strong></p>
  <p>
    <img src="https://img.shields.io/badge/目标器件-Intel_Arria_10_GX_(10AX115N3F40E2SG)-0f766e?style=flat-square" alt="FPGA">
    <img src="https://img.shields.io/badge/全壳时序签核-四温度角_100_MHz%2B_闭合-0f766e?style=flat-square" alt="STA">
    <img src="https://img.shields.io/badge/物理板卡_HIL-PCIe_Gen3x8_%2B_DDR4_实测通过-1d4ed8?style=flat-square" alt="HIL">
    <img src="https://img.shields.io/badge/异构对标-同口径_EPYC_CPU_与_V100_GPU-334155?style=flat-square" alt="Benchmarks">
    <img src="https://img.shields.io/badge/开源协议-MIT-64748b?style=flat-square" alt="License">
  </p>
  <p>
    <a href="https://github.com/aHappend/vulcan-showcase"><strong>Vulcan 总览</strong></a> · <a href="https://github.com/aHappend/bellows-l">Bellows-L (LZ4)</a> · <a href="https://github.com/aHappend/billet-t">Billet-T (FFT)</a> · <a href="https://github.com/aHappend/billet-f">Billet-F (FIR)</a> · <a href="https://github.com/aHappend/crucible-g">Crucible-G (3D)</a> · <a href="https://github.com/aHappend/furnace-x">Furnace-X (DMA/CRC)</a> · <a href="https://github.com/aHappend/hammer-v">Hammer-V (RISC-V)</a> · <a href="https://github.com/aHappend/rivet-a">Rivet-A (AES-GCM)</a> · <a href="https://github.com/aHappend/rivet-h">Rivet-H (SHA-256)</a> · <a href="https://github.com/aHappend/swage-s">Swage-S (ISP)</a> · <a href="https://github.com/aHappend/sable">SABLE</a> · <a href="README.md"><strong>English</strong></a>
  </p>
</div>

---

**Furnace-X** 提供高吞吐主存数据搬移、多字节并行线性 CRC-32C 拍级/尾字节流水线及描述符驱动 DMA 引擎（`FURNACE-X1` 已完成 Arria 10 物理上板闭环验证；多描述符分散聚集代际 `FURNACE-X3` 正处于 v3.0 全壳静态时序签核阶段）。

## Vulcan 3.0 全壳物理上板签核总表

`chips/` 目录下的所有芯片均在 **完整 Intel Arria 10 GX PCIe Gen3x8 + DDR4-2133 平台外壳**（`10AX115N3F40E2SG`，Quartus Prime Standard `17.1.0`）内完成布局布线与四温度电压角静态时序闭合，并通过真实物理板卡上板闭环测试（`board_hil`）以及同机 `AMD EPYC 7662` CPU 与 `NVIDIA Tesla V100` GPU 同口径基准测试。

| 代际 | 芯片代号 | 微架构与工程验证范围 | 全壳四角静态时序（STA） | 含外壳整芯片资源占用 | 物理板卡上板（HIL） | 公开工程交付物 |
| :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| **Gen-1 (v3.0)** | [**FURNACE-X1**](chips/furnace-x1/README.zh-CN.md) | 宽拍流式 CRC-32C 与 DMA 卸载引擎 · 并行线性拍级/尾字节 CRC 流水线、包累加器与 DDR4 邮箱桥 | **`126.37 MHz`**（`WNS +2.087 ns`）<br><sub>PCIe `276.17` · DDR4 `299.58 MHz`</sub> | `53,787 ALMs (13%)`<br><sub>`1 DSPs` · `174 M20K`</sub> | **实测通过**<br><sub>PCIe Gen3x8 + DDR4</sub> | [**`REPORT.pdf`**](chips/furnace-x1/REPORT.pdf) · [RTL](chips/furnace-x1/rtl/) |

> **在研流水线进展：** `FURNACE-X3`（v3.0 多描述符分散聚集 DMA 引擎）已全部通过 6 项仿真、GPU 对照与负向故障注入门禁，当前正在执行全壳 Quartus 17.1 静态时序签核与上板验证。

## 工程签核报告图文预览

### FURNACE-X1 · Vulcan 3.0 工程签核报告图文预览（[`chips/furnace-x1/REPORT.pdf`](chips/furnace-x1/REPORT.pdf)）
<table>
  <tr>
    <td align="center" width="33%"><a href="chips/furnace-x1/REPORT.pdf"><img src="chips/furnace-x1/report_preview/page-1.png" width="100%" alt="FURNACE-X1 第 1 页"></a><br><sub><strong>第 1 页 · 芯片定位与微架构总览</strong></sub></td>
    <td align="center" width="33%"><a href="chips/furnace-x1/REPORT.pdf"><img src="chips/furnace-x1/report_preview/page-2.png" width="100%" alt="FURNACE-X1 第 2 页"></a><br><sub><strong>第 2 页 · 数据通路设计与验证矩阵</strong></sub></td>
    <td align="center" width="33%"><a href="chips/furnace-x1/REPORT.pdf"><img src="chips/furnace-x1/report_preview/page-3.png" width="100%" alt="FURNACE-X1 第 3 页"></a><br><sub><strong>第 3 页 · 全壳时序、上板实测与基准对比</strong></sub></td>
  </tr>
</table>

## 仓库目录结构

```text
furnace-x/
├── README.zh-CN.md         # 正式简体中文技术文档
├── README.md               # 正式英文技术文档
├── brand/                  # 深浅色自适应矢量品牌标识
├── chips/
│   └── furnace-x1/          # FURNACE-X1 (RTL, tests, STA/HIL receipts, REPORT.pdf)
├── archive-v2/             # Deduplicated pre-3.0 historical design snapshots
└── LICENSE                 # MIT 开源许可证
```

## 早期版本归档（`archive-v2/`）

尚未合入 3.0 真板主线的早期探索代际（[`furnace-x2`](archive-v2/furnace-x2/), [`furnace-x3`](archive-v2/furnace-x3/), [`furnace-x4`](archive-v2/furnace-x4/)）已统一归整至 [`archive-v2/`](archive-v2/README.zh-CN.md) 独立目录，并与上方 100% 真板上板签核的 `chips/` 主展目录严格区分。
