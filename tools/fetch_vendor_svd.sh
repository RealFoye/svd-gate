#!/bin/sh
# The bundled SVD covers the peripherals svd-gate checks (RCC, FLASH, GPIO, USART, TIM, NVIC),
# written from RM0090. For the full vendor SVD (not redistributed here), fetch it and point
# spec.yaml at it with `svd: path/to/STM32F407.svd`.
set -eu
OUT="${1:-STM32F407.svd}"
curl -fL -o "$OUT" https://raw.githubusercontent.com/cmsis-svd/cmsis-svd-data/main/data/STMicro/STM32F407.svd
echo "saved $OUT"
