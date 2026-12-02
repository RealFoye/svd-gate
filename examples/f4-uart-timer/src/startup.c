#include <stdint.h>

extern uint32_t _estack;
extern uint32_t _sidata;
extern uint32_t _sdata;
extern uint32_t _edata;
extern uint32_t _sbss;
extern uint32_t _ebss;
extern int main(void);
void Reset_Handler(void);
void Default_Handler(void);
void TIM2_IRQHandler(void) __attribute__((weak, alias("Default_Handler")));

void Default_Handler(void)
{
    for (;;)
    {
    }
}

/* 16 core vectors + 82 IRQs (STM32F407) */
__attribute__((section(".isr_vector"), used))
static void (*const vectors[16 + 82])(void) = {
    [0] = (void (*)(void))(&_estack),
    [1] = Reset_Handler,
    [2 ... 15] = Default_Handler,
    [16 ... 16 + 27] = Default_Handler,
    [16 + 28] = TIM2_IRQHandler,
    [16 + 29 ... 16 + 81] = Default_Handler,
};

void Reset_Handler(void)
{
    uint32_t *src = &_sidata;
    uint32_t *dst = &_sdata;
    /* Linker symbols bound the same RAM region; MISRA 18.3 deviation documented in README. */
    while (dst < &_edata) // cppcheck-suppress comparePointers
    {
        *dst = *src;
        dst++;
        src++;
    }
    dst = &_sbss;
    while (dst < &_ebss) // cppcheck-suppress comparePointers
    {
        *dst = 0u;
        dst++;
    }
    (void)main();
    for (;;)
    {
    }
}
