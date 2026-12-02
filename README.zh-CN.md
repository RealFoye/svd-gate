# svd-gate

[English](README.md) | **简体中文**

给 AI Agent 写的固件做寄存器级核对。

现在让 Agent 写嵌入式 C，一般会在仿真器里闭环：编译、放进 QEMU 或 Renode 跑、读串口、改代码、再跑。问题出在仿真器没模拟的那部分：Renode 里，波特率寄存器按错的时钟算、USART 时钟门没开、引脚复用选错、168 MHz 下 Flash 等待周期是 0，串口照样打印 `"boot ok"`。这些都能过串口检查，上板就出错。

svd-gate 把固件在仿真里的每一次寄存器写入重放出来，用芯片的 SVD 逐字段解码最终状态，再和一份简短的 `spec.yaml` 对：时钟树、波特率、定时器频率、引脚模式、中断。每条失败都写明寄存器、字段、现在的值和应有的值，Agent 一步就能改对。

```
firmware.c ──► arm-none-eabi-gcc ──► Renode ──┬─► 串口文本、引脚电平 ──► behavior 门（现有 Agent 查的）
                                              └─► 全部寄存器写入 ──► SVD 解码 ──► 对 spec ──► registers 门
                                   cppcheck MISRA 插件 ──► misra 门      主机单测 + gcov ──► coverage 门
```

## 串口检查漏掉、svd-gate 能抓到的

用 [`bench/`](bench/) 里的埋错基准测：对一份已知正确的 STM32F407 固件（[`examples/f4-uart-timer`](examples/f4-uart-timer)）做 35 处修改，每个版本在 Renode 里跑一次，用同一次运行结果分别给两种判据打分。

| 判据 | 判失败的错误（共 27） | 只给警告 | 8 个正确变体上的误报 |
|---|---|---|---|
| 串口文本 + 引脚电平（仿真闭环 Agent 现在查的） | 3（11 %） | 0 | 0 |
| 串口 + 引脚 + svd-gate | 26（96 %） | 1 | 0 |

| 错误类别 | 数量 | 只看串口/引脚抓到 | 加 svd-gate 抓到 |
|---|---|---|---|
| USART（按错时钟算波特率、UE/TE 没开、校验、停止位、OVER8） | 9 | 0 | 9 |
| 时钟树（Flash 等待周期、APB1 超 42 MHz、PLL 越界） | 6 | 0 | 6 |
| 引脚（时钟门、复用、模式、LED 引脚错） | 7 | 1 | 7 |
| 定时器和中断（定时器时钟 ×2、差一、时钟门、NVIC、UIE） | 5 | 2 | 4 |

只给警告的那个是 ARR 差一：999 Hz 而不是 1000 Hz，在 spec 默认 0.5 % 容差之内。svd-gate 会提示"存在整除解"；把 `tolerance_pct` 设成 0 就会判失败。串口检查能抓到的 3 个，都是直接改变输出的错误（LED 接错脚、定时器中断没开）。

每个用例 svd-gate 打印的结论见 [`bench/results/summary.md`](bench/results/summary.md)。

标签怎么定的：每处修改在真实 STM32F407 上的后果，是按参考手册 RM0090 和 Discovery 板原理图推出来的，**没有在实物板上验证过**。8 个 "ok" 变体是满足同一规格的另一种正确写法（BSRR 和 ODR、另一组 PSC/ARR、OVER8 配对应的 BRR、PLLM=4/PLLN=168、多给等待周期等），用来测误报。

我们在 Renode 1.15.3 上实测，仿真器不管：BRR 的值、RCC 时钟门、USART 的 UE 和 TE、GPIO 复用选择、Flash 等待周期、PLL 配置。Renode 的定时器按平台文件固定 10 MHz 跑，不看 RCC。只有给 USART 设 PCE 或 M 时日志里有一条警告。

## 和已有工作的区别

| | 检查什么 | 判据 |
|---|---|---|
| EmbedGym（arXiv 2611.21845）、ESP32 + QEMU 闭环 Agent（arXiv 2610.11447）、DS2Agent、Embedder | 固件在仿真器或板子上的行为 | 串口文本、测试输出、引脚电平 |
| svd-gate | 产生这些行为的寄存器状态 | SVD 解码后的字段对 spec、时钟树计算、芯片极限 |

svd-gate 不是新仿真器，也不是新 Agent，而是加进这些系统已有闭环里的一道门，让"打印对了"不再等于"做完了"。仓库里也带了一个小 Agent 和 MCP server，可以端到端跑对比。

## 安装

```sh
pip install -e ".[all]"            # svd-gate、MCP server、Agent
sudo apt install gcc-arm-none-eabi libnewlib-arm-none-eabi cppcheck
tools/install_renode.sh            # 从 GitHub releases 装 Renode 1.15.3 便携版
export RENODE=~/renode/renode
```

## 用法

```sh
svd-gate run examples/f4-uart-timer           # 编译、仿真、四道门全跑
svd-gate run examples/f4-uart-timer --gates behavior,registers -v
svd-gate decode RCC.CFGR --value 0x940A       # 逐字段解码
svd-gate check spec.yaml --trace trace.jsonl  # 核对录好的写入轨迹或寄存器快照
svd-gate bench                                # 埋错基准
```

寄存器门不依赖 Renode：可以喂 JSON Lines 轨迹（`{"op":"W","address":"0x40004408","value":"0x16d"}`）、Renode 的 `LogAllPeripheralsAccess` 日志加平台 `.repl`，或者调试器读出来的寄存器快照（`{"USART2.BRR": "0x16d", ...}`）。

### 作为 MCP server

```sh
claude mcp add svd-gate -- svd-gate mcp --root .
```

工具：`run_gates`、`build_firmware`、`simulate`、`check_registers`、`decode_register`、`list_registers`。项目必须在 `--root` 目录下。

### Agent 对比

```sh
svd-gate agent examples/f4-uart-timer-task --oracle behavior   # 只看串口和引脚
svd-gate agent examples/f4-uart-timer-task --oracle full       # 还看 svd-gate、MISRA、覆盖率
```

任务工程里 `main.c` 和 `util.c` 是空壳。Agent（通过 Anthropic API 调 Claude，默认 `claude-opus-5-5`，自适应思考）在副本上改代码、调 `run_gates`，直到通过。不管给它哪种判据，结束后都用全部四道门统一打分。**这个对比我们还没跑**：需要 API 凭据，费用记在运行者账上。循环本身用脚本模拟的模型测过（`tests/test_agent_loop.py`）。

## spec.yaml

见英文 README 的示例。STM32F4 规则检查：

* **时钟树**：时钟源就绪、PLL 输入 1–2 MHz、VCO 100–432 MHz、PLL48 = 48 MHz（警告）、SYSCLK ≤ 168、PCLK1 ≤ 42、PCLK2 ≤ 84 MHz、3.3 V 下 HCLK 对应的 Flash 等待周期；
* **USART**：RCC 时钟和复位、UE/TE/RE、字长和校验、停止位、按总线时钟和 OVER8 由 BRR 算出的波特率、中断和 NVIC、TX/RX 引脚模式和复用号；
* **定时器**：时钟、CEN、由 PSC/ARR 和"APB 分频不为 1 时定时器时钟 ×2"算出的更新频率、EGR.UG 重载 PSC、存在整除解时的差一警告、UIE 和 NVIC；
* **GPIO**：模式、输出类型、上下拉、速度、复用、输出电平（BSRR 和 ODR 写法都算）；
* 保留位被写成非复位值（警告；读改写不报）。

修复建议是具体的：`USART2_BRR: write 0x16d`、`TIM2_PSC=83, TIM2_ARR=999`、"当前值是按 84 MHz 算的"、"像是差一错误"。

## 自带的 SVD

`src/svdgate/data/STM32F407-core.svd` 由 `tools/gen_core_svd.py` 按 RM0090 生成，覆盖 RCC、FLASH、GPIOA–I、USART1–6、TIM2–7 和 NVIC 使能寄存器。ST 的完整 SVD 不在仓库里分发，用 `tools/fetch_vendor_svd.sh` 下载后在 spec 里设 `svd:` 即可。加载器处理厂商 SVD 的常见怪处（字段拆成单比特、`derivedFrom`、奇怪的数字格式）。

## 示例里的 MISRA 偏离

示例抑制了 11.4（寄存器访问需要整数转指针）、2.5 和 8.7（单文件演示里的宏和函数）、8.4（向量表和中断函数）、21.2（启动文件定义 `Reset_Handler`）。cppcheck 插件能查的其余 MISRA C:2012 规则零违规。

## 局限

* 目前只有 STM32F4。规则按芯片系列写（`src/svdgate/families/`），SVD 层是通用的。
* Renode 日志里的写入 PC 是基本块的 PC，源码行提示可能往前偏几行。
* 基准标签是推导的，没上板验证；基准只有一份固件。
* 寄存器门查的是最终状态。唯一检查的顺序规则是 PSC 写在 EGR.UG 之前；别的时序错误（比如先升 SYSCLK 再改 Flash 等待周期）查不出来。

## 许可证

Apache-2.0
