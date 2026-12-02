/* Host unit tests for util.c: gcc -Isrc tests/test_util.c src/util.c */
#include <stdio.h>
#include <string.h>
#include "util.h"

static int failures;
#define CHECK(c) do { if (!(c)) { printf("FAIL %s:%d %s\n", __FILE__, __LINE__, #c); failures++; } } while (0)

int main(void)
{
    char buf[11];
    uint32_t psc = 0, arr = 0;

    CHECK(usart_brr_over16(16000000u, 115200u) == 0x8Bu);   /* 138.9 -> 139 */
    CHECK(usart_brr_over16(42000000u, 115200u) == 365u);     /* 364.58 -> 365 = 0x16D */
    CHECK(usart_brr_over16(84000000u, 9600u) == 8750u);
    CHECK(usart_brr_over16(1000000u, 115200u) == 0u);        /* below 16x oversampling */
    CHECK(usart_brr_over16(16000000u, 0u) == 0u);
    CHECK(usart_brr_over16(168000000u, 1200u) == 0u);        /* does not fit 16 bits */

    CHECK(u32_to_dec(0u, buf) == 1u && strcmp(buf, "0") == 0);
    CHECK(u32_to_dec(4294967295u, buf) == 10u && strcmp(buf, "4294967295") == 0);
    CHECK(u32_to_dec(1000u, buf) == 4u && strcmp(buf, "1000") == 0);

    CHECK(timer_divisors(84000000u, 1000u, &psc, &arr) == 0 && psc == 83u && arr == 999u);
    CHECK(timer_divisors(16000000u, 3u, &psc, &arr) == -1);              /* not exact */
    CHECK(timer_divisors(10000u, 1000u, &psc, &arr) == 0 && psc == 0u && arr == 9u);
    CHECK(timer_divisors(1000u, 0u, &psc, &arr) == -1);
    CHECK(timer_divisors(100u, 1000u, &psc, &arr) == -1);

    printf("%d failure(s)\n", failures);
    return failures != 0;
}
