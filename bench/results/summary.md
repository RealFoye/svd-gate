| oracle | bugs failed | bugs only warned | false alarms on correct variants |
|---|---|---|---|
| UART + pins only | 3/27 (11%) | 0 | 0/8 (0%) |
| UART + pins + svd-gate | 26/27 (96%) | 1 | 0/8 (0%) |

| category | bugs | caught by behavior | caught by svd-gate |
|---|---|---|---|
| clock | 6 | 0 | 6 |
| pins | 7 | 1 | 7 |
| timer | 5 | 2 | 4 |
| usart | 9 | 0 | 9 |

| mutation | label | behavior | svd-gate | first svd-gate finding |
|---|---|---|---|---|
| baseline | baseline | pass | pass |  |
| brr_uses_pclk2 | bug | pass | FAIL | FAIL USART2.BRR: baud 57613 from BRR=0x2d9 at PCLK1=42 MHz (OVER8=0), error -49.99% [expected 115200 ±2.0%, go |
| brr_uses_hclk | bug | pass | FAIL | FAIL USART2.BRR: baud 28807 from BRR=0x5b2 at PCLK1=42 MHz (OVER8=0), error -74.99% [expected 115200 ±2.0%, go |
| baud_9600 | bug | pass | FAIL | FAIL USART2.BRR: baud 9600 from BRR=0x1117 at PCLK1=42 MHz (OVER8=0), error -91.67% [expected 115200 ±2.0%, go |
| no_usart2_clock | bug | pass | FAIL | FAIL RCC.APB1ENR.USART2EN: USART2 clock enabled in RCC (simulators run the peripheral without it; silicon does |
| no_ue | bug | pass | FAIL | FAIL USART2.CR1.UE: USART2 enabled (UE) [expected 1, got 0]
     fix: USART2_CR1: set UE=1 (register becomes 0 |
| no_te | bug | pass | FAIL | FAIL USART2.CR1.TE: USART2 transmitter enabled (TE) [expected 1, got 0]
     fix: USART2_CR1: set TE=1 (regist |
| parity_on | bug | pass | FAIL | FAIL USART2.CR1.PCE: parity none [expected 0, got 1]
     fix: USART2_CR1: set PCE=0 (register becomes 0x00002 |
| two_stop_bits | bug | pass | FAIL | FAIL USART2.CR2.STOP: 1 stop bit(s) [expected 0x0, got 0x2]
     fix: USART2_CR2: set STOP=0x0 (register becom |
| over8_without_brr | bug | pass | FAIL | FAIL USART2.BRR.DIV_Fraction: DIV_Fraction[3] must be 0 when OVER8=1 [expected 0, got 1]
     fix: clear BRR b |
| no_gpioa_clock | bug | pass | FAIL | FAIL RCC.AHB1ENR.GPIOAEN: GPIOA clock enabled in RCC (simulators run the peripheral without it; silicon does n |
| no_af_select | bug | pass | FAIL | FAIL GPIOA.AFRL[PA2]: PA2 alternate function AF7 [expected 7, got 0]
     fix: GPIOA_AFRL: bits [11:8] = 0b111 |
| wrong_af | bug | pass | FAIL | FAIL GPIOA.AFRL[PA2]: PA2 alternate function AF7 [expected 7, got 8]
     fix: GPIOA_AFRL: bits [11:8] = 0b111 |
| pa2_as_output | bug | pass | FAIL | FAIL GPIOA.MODER[PA2]: PA2 mode af [expected af, got output]
     fix: GPIOA_MODER: bits [5:4] = 0b10 (registe |
| led_no_output_mode | bug | pass | FAIL | FAIL GPIOD.MODER[PD12]: PD12 mode output [expected output, got input]
     fix: GPIOD_MODER: bits [25:24] = 0b |
| no_gpiod_clock | bug | pass | FAIL | FAIL RCC.AHB1ENR.GPIODEN: GPIOD clock enabled in RCC (simulators run the peripheral without it; silicon does n |
| led_wrong_pin | bug | FAIL | FAIL | FAIL GPIOD.ODR[PD12]: PD12 driven high [expected high, got low]
     fix: write 1<<12 to GPIOD_BSRR
     last  |
| flash_0ws | bug | pass | FAIL | FAIL FLASH.ACR.LATENCY: flash latency 0 WS for HCLK 168 MHz; the CPU will fetch garbage on silicon (simulators |
| flash_3ws | bug | pass | FAIL | FAIL FLASH.ACR.LATENCY: flash latency 3 WS for HCLK 168 MHz; the CPU will fetch garbage on silicon (simulators |
| apb1_div2 | bug | pass | FAIL | FAIL RCC.CFGR.PPRE1: PCLK1 84 MHz vs max 42 MHz [expected <= 42 MHz, got 84 MHz]
     fix: set PPRE1 so APB1 = |
| plln_432 | bug | pass | FAIL | FAIL RCC.CFGR.SW: SYSCLK 216 MHz vs max 168 MHz [expected <= 168 MHz, got 216 MHz] |
| pllm_4 | bug | pass | FAIL | FAIL RCC.PLLCFGR.PLLN: PLL PLLN outside limits [expected 100-432 MHz, got VCO 672 MHz] |
| pll_from_hsi | bug | pass | FAIL | FAIL RCC.PLLCFGR.PLLN: PLL PLLN outside limits [expected 100-432 MHz, got VCO 672 MHz] |
| timer_clock_1x | bug | pass | FAIL | FAIL TIM2.PSC/ARR: update rate 2000 Hz from PSC=41, ARR=999 at 84 MHz (error +100.000%) [expected 1000 Hz ±0.5 |
| arr_off_by_one | bug | pass | pass | WARN TIM2.PSC/ARR: rate is -0.100% off although 1000 Hz divides exactly; looks like an off-by-one (the counter |
| no_tim2_clock | bug | pass | FAIL | FAIL RCC.APB1ENR.TIM2EN: TIM2 clock enabled in RCC (simulators run the peripheral without it; silicon does not |
| no_nvic_enable | bug | FAIL | FAIL | FAIL NVIC.ISER0: TIM2 interrupt (IRQ 28) enabled in NVIC [expected bit 28=1, got bit 28=0]
     fix: NVIC_Enab |
| no_uie | bug | FAIL | FAIL | FAIL TIM2.DIER.UIE: TIM2 update interrupt enabled (UIE) [expected 1, got 0]
     fix: TIM2_DIER: set UIE=1 (re |
| ok_led_via_odr | ok | pass | pass |  |
| ok_brr_literal | ok | pass | pass |  |
| ok_over8 | ok | pass | pass |  |
| ok_other_psc_arr | ok | pass | pass |  |
| ok_pll_m4_n168 | ok | pass | pass |  |
| ok_more_wait_states | ok | pass | pass |  |
| ok_cr2_left_at_reset | ok | pass | pass |  |
| ok_rx_also_on | ok | pass | pass |  |
| smell_no_ug | smell | pass | pass | WARN TIM2.EGR.UG: PSC is buffered: it only loads on an update event; without EGR.UG the first period runs at t |
