#ifndef UTIL_H
#define UTIL_H
#include <stdint.h>

/* USART BRR value for oversampling by 16, rounded to nearest. 0 if impossible. */
uint32_t usart_brr_over16(uint32_t pclk_hz, uint32_t baud);

/* Decimal formatting into buf (>= 11 bytes). Returns the length written. */
uint32_t u32_to_dec(uint32_t value, char *buf);

/* Timer prescaler/reload so that clk/((psc+1)*(arr+1)) == rate_hz exactly,
 * using a 1 MHz tick when possible. Returns 0 on success. */
int32_t timer_divisors(uint32_t clk_hz, uint32_t rate_hz, uint32_t *psc, uint32_t *arr);

#endif
