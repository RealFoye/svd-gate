/* Minimal STM32F407 register map (RM0090). Only what this example uses. */
#ifndef REGS_H
#define REGS_H
#include <stdint.h>

#define REG32(addr) (*(volatile uint32_t *)(addr))

/* RCC */
#define RCC_BASE        0x40023800u
#define RCC_CR          REG32(RCC_BASE + 0x00u)
#define RCC_PLLCFGR     REG32(RCC_BASE + 0x04u)
#define RCC_CFGR        REG32(RCC_BASE + 0x08u)
#define RCC_AHB1ENR     REG32(RCC_BASE + 0x30u)
#define RCC_APB1ENR     REG32(RCC_BASE + 0x40u)
#define RCC_CR_HSEON    (1u << 16)
#define RCC_CR_HSERDY   (1u << 17)
#define RCC_CR_PLLON    (1u << 24)
#define RCC_CR_PLLRDY   (1u << 25)
#define RCC_CFGR_SW_PLL (2u << 0)
#define RCC_CFGR_SWS_MSK (3u << 2)
#define RCC_CFGR_SWS_PLL (2u << 2)
#define RCC_AHB1ENR_GPIOAEN (1u << 0)
#define RCC_AHB1ENR_GPIODEN (1u << 3)
#define RCC_APB1ENR_TIM2EN  (1u << 0)
#define RCC_APB1ENR_USART2EN (1u << 17)

/* FLASH */
#define FLASH_ACR       REG32(0x40023C00u)

/* GPIO */
#define GPIOA_BASE      0x40020000u
#define GPIOD_BASE      0x40020C00u
#define GPIO_MODER(b)   REG32((b) + 0x00u)
#define GPIO_ODR(b)     REG32((b) + 0x14u)
#define GPIO_BSRR(b)    REG32((b) + 0x18u)
#define GPIO_AFRL(b)    REG32((b) + 0x20u)

/* USART2 */
#define USART2_BASE     0x40004400u
#define USART2_SR       REG32(USART2_BASE + 0x00u)
#define USART2_DR       REG32(USART2_BASE + 0x04u)
#define USART2_BRR      REG32(USART2_BASE + 0x08u)
#define USART2_CR1      REG32(USART2_BASE + 0x0Cu)
#define USART2_CR2      REG32(USART2_BASE + 0x10u)
#define USART_SR_TXE    (1u << 7)
#define USART_CR1_TE    (1u << 3)
#define USART_CR1_RE    (1u << 2)
#define USART_CR1_PCE   (1u << 10)
#define USART_CR1_M     (1u << 12)
#define USART_CR1_UE    (1u << 13)
#define USART_CR1_OVER8 (1u << 15)

/* TIM2 */
#define TIM2_BASE       0x40000000u
#define TIM2_CR1        REG32(TIM2_BASE + 0x00u)
#define TIM2_DIER       REG32(TIM2_BASE + 0x0Cu)
#define TIM2_SR         REG32(TIM2_BASE + 0x10u)
#define TIM2_EGR        REG32(TIM2_BASE + 0x14u)
#define TIM2_PSC        REG32(TIM2_BASE + 0x28u)
#define TIM2_ARR        REG32(TIM2_BASE + 0x2Cu)
#define TIM_CR1_CEN     (1u << 0)
#define TIM_DIER_UIE    (1u << 0)
#define TIM_SR_UIF      (1u << 0)
#define TIM_EGR_UG      (1u << 0)

/* NVIC */
#define NVIC_ISER0      REG32(0xE000E100u)
#define TIM2_IRQn       28u

#endif
