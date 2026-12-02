/*
 * Task: STM32F407 Discovery (8 MHz HSE).
 *  - SYSCLK 168 MHz from the PLL, APB1 42 MHz, APB2 84 MHz.
 *  - USART2 TX on PA2 (AF7), 115200 8N1. Print "boot ok".
 *  - TIM2 update interrupt at 1 kHz; after 10 ticks print "timer ok"
 *    and switch on the green LED (PD12).
 */
#include "regs.h"
#include "util.h"

#define HCLK_HZ  168000000u
#define PCLK1_HZ 42000000u
#define TIM2_CLK_HZ (2u * PCLK1_HZ) /* APB1 prescaler != 1 -> timers run at 2x PCLK1 */

static volatile uint32_t ticks;

static void clock_init(void)
{
    RCC_CR |= RCC_CR_HSEON;
    while ((RCC_CR & RCC_CR_HSERDY) == 0u)
    {
    }
    /* PLLM=8, PLLN=336, PLLP=2 (enc 0), PLLSRC=HSE, PLLQ=7; keep reserved bits */
    RCC_PLLCFGR = (RCC_PLLCFGR & 0xF0BC8000u) | 8u | ((uint32_t)336u << 6) | ((uint32_t)1u << 22) | ((uint32_t)7u << 24);
    RCC_CR |= RCC_CR_PLLON;
    while ((RCC_CR & RCC_CR_PLLRDY) == 0u)
    {
    }
    FLASH_ACR = 5u | ((uint32_t)1u << 8) | ((uint32_t)1u << 9) | ((uint32_t)1u << 10); /* 5 WS, prefetch, I/D cache */
    /* HPRE=1, PPRE1=/4 (0b101), PPRE2=/2 (0b100), SW=PLL */
    RCC_CFGR = (RCC_CFGR & ~0x0000FCF3u) | ((uint32_t)5u << 10) | ((uint32_t)4u << 13) | RCC_CFGR_SW_PLL;
    while ((RCC_CFGR & RCC_CFGR_SWS_MSK) != RCC_CFGR_SWS_PLL)
    {
    }
}

static void uart_init(void)
{
    RCC_AHB1ENR |= RCC_AHB1ENR_GPIOAEN;
    RCC_APB1ENR |= RCC_APB1ENR_USART2EN;
    GPIO_MODER(GPIOA_BASE) = (GPIO_MODER(GPIOA_BASE) & ~(3u << 4)) | (2u << 4); /* PA2 AF */
    GPIO_AFRL(GPIOA_BASE) = (GPIO_AFRL(GPIOA_BASE) & ~(0xFu << 8)) | (7u << 8);   /* AF7 */
    USART2_BRR = usart_brr_over16(PCLK1_HZ, 115200u);
    USART2_CR2 = 0u;                                                              /* 1 stop bit */
    USART2_CR1 = USART_CR1_UE | USART_CR1_TE;                                     /* 8N1, TX */
}

static void uart_puts(const char *s)
{
    const char *p = s;
    while (*p != '\0')
    {
        while ((USART2_SR & USART_SR_TXE) == 0u)
        {
        }
        USART2_DR = (uint32_t)(uint8_t)*p;
        p++;
    }
}

static void timer_init(void)
{
    uint32_t psc = 0u;
    uint32_t arr = 0u;
    RCC_APB1ENR |= RCC_APB1ENR_TIM2EN;
    (void)timer_divisors(TIM2_CLK_HZ, 1000u, &psc, &arr);
    TIM2_PSC = psc;
    TIM2_ARR = arr;
    TIM2_EGR = TIM_EGR_UG;     /* load PSC/ARR now */
    TIM2_SR = 0u;              /* drop the UIF that UG raised */
    TIM2_DIER = TIM_DIER_UIE;
    NVIC_ISER0 = (uint32_t)1u << TIM2_IRQn;
    TIM2_CR1 = TIM_CR1_CEN;
}

static void led_init(void)
{
    RCC_AHB1ENR |= RCC_AHB1ENR_GPIODEN;
    GPIO_MODER(GPIOD_BASE) = (GPIO_MODER(GPIOD_BASE) & ~(3u << 24)) | (1u << 24); /* PD12 output */
}

void TIM2_IRQHandler(void)
{
    if ((TIM2_SR & TIM_SR_UIF) != 0u)
    {
        TIM2_SR = ~TIM_SR_UIF;
        ticks++;
    }
}

int main(void)
{
    char num[11];
    clock_init();
    uart_init();
    led_init();
    uart_puts("boot ok\r\n");
    timer_init();
    while (ticks < 10u)
    {
    }
    GPIO_BSRR(GPIOD_BASE) = (uint32_t)1u << 12; /* LED on */
    (void)u32_to_dec(ticks, num);
    uart_puts("timer ok ");
    uart_puts(num);
    uart_puts("\r\n");
    for (;;)
    {
    }
}
