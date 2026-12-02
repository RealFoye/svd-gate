#include "util.h"

uint32_t usart_brr_over16(uint32_t pclk_hz, uint32_t baud)
{
    uint32_t brr = 0u;
    if ((baud != 0u) && (pclk_hz >= (16u * baud)))
    {
        brr = (pclk_hz + (baud / 2u)) / baud;
        if (brr > 0xFFFFu)
        {
            brr = 0u;
        }
    }
    return brr;
}

uint32_t u32_to_dec(uint32_t value, char *buf)
{
    char tmp[10];
    uint32_t n = 0u;
    uint32_t v = value;
    uint32_t i;
    do
    {
        tmp[n] = "0123456789"[v % 10u];
        n++;
        v /= 10u;
    } while (v != 0u);
    for (i = 0u; i < n; i++)
    {
        buf[i] = tmp[n - 1u - i];
    }
    buf[n] = '\0';
    return n;
}

int32_t timer_divisors(uint32_t clk_hz, uint32_t rate_hz, uint32_t *psc, uint32_t *arr)
{
    int32_t rc = -1;
    if ((rate_hz != 0u) && (clk_hz >= rate_hz))
    {
        uint32_t total = clk_hz / rate_hz;
        if ((clk_hz % rate_hz) == 0u)
        {
            if (((clk_hz % 1000000u) == 0u) && ((1000000u % rate_hz) == 0u))
            {
                *psc = (clk_hz / 1000000u) - 1u;
                *arr = (1000000u / rate_hz) - 1u;
            }
            else
            {
                *psc = 0u;
                *arr = total - 1u;
            }
            rc = 0;
        }
    }
    return rc;
}
