#include "util.h"

/* TODO: implement the functions declared in util.h. */
uint32_t usart_brr_over16(uint32_t pclk_hz, uint32_t baud)
{
    (void)pclk_hz;
    (void)baud;
    return 0u;
}

uint32_t u32_to_dec(uint32_t value, char *buf)
{
    (void)value;
    buf[0] = '\0';
    return 0u;
}

int32_t timer_divisors(uint32_t clk_hz, uint32_t rate_hz, uint32_t *psc, uint32_t *arr)
{
    (void)clk_hz;
    (void)rate_hz;
    *psc = 0u;
    *arr = 0u;
    return -1;
}
