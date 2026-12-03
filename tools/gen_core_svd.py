#!/usr/bin/env python3
"""Generate src/svdgate/data/STM32F407-core.svd.

A small, hand-written SVD that covers the peripherals svd-gate's STM32F4 rules
use (RCC, FLASH, GPIO, USART, basic/general timers, NVIC). Register layouts are
transcribed from the STM32F405/407 reference manual (RM0090). It is enough to
run every example and test without downloading a vendor SVD; point
``--svd`` at a full vendor file for complete decoding.
"""
from __future__ import annotations

import sys
from pathlib import Path
from xml.sax.saxutils import escape


def f(name, lsb, width=1, access=None, desc="", mwv=None):
    return dict(name=name, lsb=lsb, width=width, access=access, desc=desc, mwv=mwv)


def bits(prefix, names_at):  # [(name, bit)]
    return [f(n, b) for n, b in names_at]


def per_pin(prefix, width, start=0, count=16, access=None, mwv=None, first=0):
    return [f(f"{prefix}{i + first}", start + i * width, width, access, mwv=mwv) for i in range(count)]


RCC = ("RCC", 0x40023800, "RCC", [("RCC", 5)], [
    ("CR", 0x00, 0x00000083, [f("HSION", 0), f("HSIRDY", 1, access="read-only"), f("HSITRIM", 3, 5),
                              f("HSICAL", 8, 8, "read-only"), f("HSEON", 16), f("HSERDY", 17, access="read-only"),
                              f("HSEBYP", 18), f("CSSON", 19), f("PLLON", 24), f("PLLRDY", 25, access="read-only"),
                              f("PLLI2SON", 26), f("PLLI2SRDY", 27, access="read-only")]),
    ("PLLCFGR", 0x04, 0x24003010, [f("PLLM", 0, 6), f("PLLN", 6, 9), f("PLLP", 16, 2), f("PLLSRC", 22),
                                   f("PLLQ", 24, 4)]),
    ("CFGR", 0x08, 0x00000000, [f("SW", 0, 2), f("SWS", 2, 2, "read-only"), f("HPRE", 4, 4), f("PPRE1", 10, 3),
                                f("PPRE2", 13, 3), f("RTCPRE", 16, 5), f("MCO1", 21, 2), f("I2SSRC", 23),
                                f("MCO1PRE", 24, 3), f("MCO2PRE", 27, 3), f("MCO2", 30, 2)]),
    ("AHB1RSTR", 0x10, 0, bits("", [(f"GPIO{c}RST", i) for i, c in enumerate("ABCDEFGHI")] +
                                [("CRCRST", 12), ("DMA1RST", 21), ("DMA2RST", 22), ("ETHMACRST", 25),
                                 ("OTGHSRST", 29)])),
    ("APB1RSTR", 0x20, 0, bits("", [("TIM2RST", 0), ("TIM3RST", 1), ("TIM4RST", 2), ("TIM5RST", 3), ("TIM6RST", 4),
                                ("TIM7RST", 5), ("TIM12RST", 6), ("TIM13RST", 7), ("TIM14RST", 8), ("WWDGRST", 11),
                                ("SPI2RST", 14), ("SPI3RST", 15), ("USART2RST", 17), ("USART3RST", 18),
                                ("UART4RST", 19), ("UART5RST", 20), ("I2C1RST", 21), ("I2C2RST", 22), ("I2C3RST", 23),
                                ("CAN1RST", 25), ("CAN2RST", 26), ("PWRRST", 28), ("DACRST", 29)])),
    ("APB2RSTR", 0x24, 0, bits("", [("TIM1RST", 0), ("TIM8RST", 1), ("USART1RST", 4), ("USART6RST", 5), ("ADCRST", 8),
                                ("SDIORST", 11), ("SPI1RST", 12), ("SYSCFGRST", 14), ("TIM9RST", 16),
                                ("TIM10RST", 17), ("TIM11RST", 18)])),
    ("AHB1ENR", 0x30, 0x00100000, bits("", [(f"GPIO{c}EN", i) for i, c in enumerate("ABCDEFGHI")] +
                                       [("CRCEN", 12), ("BKPSRAMEN", 18), ("CCMDATARAMEN", 20), ("DMA1EN", 21),
                                        ("DMA2EN", 22), ("ETHMACEN", 25), ("OTGHSEN", 29)])),
    ("APB1ENR", 0x40, 0, bits("", [("TIM2EN", 0), ("TIM3EN", 1), ("TIM4EN", 2), ("TIM5EN", 3), ("TIM6EN", 4),
                               ("TIM7EN", 5), ("TIM12EN", 6), ("TIM13EN", 7), ("TIM14EN", 8), ("WWDGEN", 11),
                               ("SPI2EN", 14), ("SPI3EN", 15), ("USART2EN", 17), ("USART3EN", 18), ("UART4EN", 19),
                               ("UART5EN", 20), ("I2C1EN", 21), ("I2C2EN", 22), ("I2C3EN", 23), ("CAN1EN", 25),
                               ("CAN2EN", 26), ("PWREN", 28), ("DACEN", 29)])),
    ("APB2ENR", 0x44, 0, bits("", [("TIM1EN", 0), ("TIM8EN", 1), ("USART1EN", 4), ("USART6EN", 5), ("ADC1EN", 8),
                               ("ADC2EN", 9), ("ADC3EN", 10), ("SDIOEN", 11), ("SPI1EN", 12), ("SYSCFGEN", 14),
                               ("TIM9EN", 16), ("TIM10EN", 17), ("TIM11EN", 18)])),
])

FLASH = ("FLASH", 0x40023C00, "FLASH", [("FLASH", 4)], [
    ("ACR", 0x00, 0, [f("LATENCY", 0, 3), f("PRFTEN", 8), f("ICEN", 9), f("DCEN", 10), f("ICRST", 11),
                      f("DCRST", 12)]),
])


def gpio_regs(moder, ospeedr, pupdr):
    return [
        ("MODER", 0x00, moder, per_pin("MODER", 2)),
        ("OTYPER", 0x04, 0, per_pin("OT", 1)),
        ("OSPEEDR", 0x08, ospeedr, per_pin("OSPEEDR", 2)),
        ("PUPDR", 0x0C, pupdr, per_pin("PUPDR", 2)),
        ("IDR", 0x10, 0, per_pin("IDR", 1, access="read-only")),
        ("ODR", 0x14, 0, per_pin("ODR", 1)),
        ("BSRR", 0x18, 0, per_pin("BS", 1, access="write-only") + per_pin("BR", 1, 16, access="write-only")),
        ("LCKR", 0x1C, 0, per_pin("LCK", 1) + [f("LCKK", 16)]),
        ("AFRL", 0x20, 0, per_pin("AFRL", 4, count=8)),
        ("AFRH", 0x24, 0, per_pin("AFRH", 4, count=8, first=8)),
    ]


GPIO = [
    ("GPIOA", 0x40020000, "GPIO", [], gpio_regs(0xA8000000, 0x0C000000, 0x64000000)),
    ("GPIOB", 0x40020400, "GPIO", [], gpio_regs(0x00000280, 0x000000C0, 0x00000100)),
    ("GPIOC", 0x40020800, "GPIO", [], gpio_regs(0, 0, 0)),
] + [(f"GPIO{c}", 0x40020000 + 0x400 * i, "GPIO", [], "GPIOC") for i, c in enumerate("ABCDEFGHI") if c not in "ABC"]

USART_REGS = [
    ("SR", 0x00, 0x000000C0, [f("PE", 0, access="read-only"), f("FE", 1, access="read-only"),
                              f("NF", 2, access="read-only"), f("ORE", 3, access="read-only"),
                              f("IDLE", 4, access="read-only"), f("RXNE", 5, mwv="zeroToClear"),
                              f("TC", 6, mwv="zeroToClear"), f("TXE", 7, access="read-only"),
                              f("LBD", 8, mwv="zeroToClear"), f("CTS", 9, mwv="zeroToClear")]),
    ("DR", 0x04, 0, [f("DR", 0, 9)]),
    ("BRR", 0x08, 0, [f("DIV_Fraction", 0, 4), f("DIV_Mantissa", 4, 12)]),
    ("CR1", 0x0C, 0, [f("SBK", 0), f("RWU", 1), f("RE", 2), f("TE", 3), f("IDLEIE", 4), f("RXNEIE", 5), f("TCIE", 6),
                      f("TXEIE", 7), f("PEIE", 8), f("PS", 9), f("PCE", 10), f("WAKE", 11), f("M", 12), f("UE", 13),
                      f("OVER8", 15)]),
    ("CR2", 0x10, 0, [f("ADD", 0, 4), f("LBDL", 5), f("LBDIE", 6), f("LBCL", 8), f("CPHA", 9), f("CPOL", 10),
                      f("CLKEN", 11), f("STOP", 12, 2), f("LINEN", 14)]),
    ("CR3", 0x14, 0, [f("EIE", 0), f("IREN", 1), f("IRLP", 2), f("HDSEL", 3), f("NACK", 4), f("SCEN", 5),
                      f("DMAR", 6), f("DMAT", 7), f("RTSE", 8), f("CTSE", 9), f("CTSIE", 10), f("ONEBIT", 11)]),
    ("GTPR", 0x18, 0, [f("PSC", 0, 8), f("GT", 8, 8)]),
]
USART = [("USART1", 0x40011000, "USART", [("USART1", 37)], USART_REGS),
         ("USART2", 0x40004400, "USART", [("USART2", 38)], "USART1"),
         ("USART3", 0x40004800, "USART", [("USART3", 39)], "USART1"),
         ("UART4", 0x40004C00, "USART", [("UART4", 52)], "USART1"),
         ("UART5", 0x40005000, "USART", [("UART5", 53)], "USART1"),
         ("USART6", 0x40011400, "USART", [("USART6", 71)], "USART1")]


def tim_regs(arr_width):
    return [
        ("CR1", 0x00, 0, [f("CEN", 0), f("UDIS", 1), f("URS", 2), f("OPM", 3), f("DIR", 4), f("CMS", 5, 2),
                          f("ARPE", 7), f("CKD", 8, 2)]),
        ("CR2", 0x04, 0, [f("CCDS", 3), f("MMS", 4, 3), f("TI1S", 7)]),
        ("SMCR", 0x08, 0, [f("SMS", 0, 3), f("TS", 4, 3), f("MSM", 7), f("ETF", 8, 4), f("ETPS", 12, 2),
                           f("ECE", 14), f("ETP", 15)]),
        ("DIER", 0x0C, 0, [f("UIE", 0), f("CC1IE", 1), f("CC2IE", 2), f("CC3IE", 3), f("CC4IE", 4), f("TIE", 6),
                           f("UDE", 8), f("CC1DE", 9), f("CC2DE", 10), f("CC3DE", 11), f("CC4DE", 12), f("TDE", 14)]),
        ("SR", 0x10, 0, [f(n, b, mwv="zeroToClear") for n, b in
                         (("UIF", 0), ("CC1IF", 1), ("CC2IF", 2), ("CC3IF", 3), ("CC4IF", 4), ("TIF", 6),
                          ("CC1OF", 9), ("CC2OF", 10), ("CC3OF", 11), ("CC4OF", 12))]),
        ("EGR", 0x14, 0, [f("UG", 0, access="write-only"), f("TG", 6, access="write-only")]),
        ("CNT", 0x24, 0, [f("CNT", 0, arr_width)]),
        ("PSC", 0x28, 0, [f("PSC", 0, 16)]),
        ("ARR", 0x2C, (1 << arr_width) - 1, [f("ARR", 0, arr_width)]),
    ]


# Basic timers (RM0090 section 19): no direction, center-aligned mode, slave controller or channels
BASIC_TIM_REGS = [
    ("CR1", 0x00, 0, [f("CEN", 0), f("UDIS", 1), f("URS", 2), f("OPM", 3), f("ARPE", 7)]),
    ("CR2", 0x04, 0, [f("MMS", 4, 3)]),
    ("DIER", 0x0C, 0, [f("UIE", 0), f("UDE", 8)]),
    ("SR", 0x10, 0, [f("UIF", 0, mwv="zeroToClear")]),
    ("EGR", 0x14, 0, [f("UG", 0, access="write-only")]),
    ("CNT", 0x24, 0, [f("CNT", 0, 16)]),
    ("PSC", 0x28, 0, [f("PSC", 0, 16)]),
    ("ARR", 0x2C, 0xFFFF, [f("ARR", 0, 16)]),
]

TIM = [("TIM2", 0x40000000, "TIM", [("TIM2", 28)], tim_regs(32)),
       ("TIM3", 0x40000400, "TIM", [("TIM3", 29)], tim_regs(16)),
       ("TIM4", 0x40000800, "TIM", [("TIM4", 30)], "TIM3"),
       ("TIM5", 0x40000C00, "TIM", [("TIM5", 50)], "TIM2"),
       ("TIM6", 0x40001000, "TIM", [("TIM6_DAC", 54)], BASIC_TIM_REGS),
       ("TIM7", 0x40001400, "TIM", [("TIM7", 55)], "TIM6")]

NVIC = ("NVIC", 0xE000E100, "NVIC", [],
        [(f"ISER{i}", 0x00 + 4 * i, 0, [f("SETENA", 0, 32, mwv="oneToSet")]) for i in range(3)] +
        [(f"ICER{i}", 0x80 + 4 * i, 0, [f("CLRENA", 0, 32, mwv="oneToClear")]) for i in range(3)])


def render(periphs) -> str:
    out = ['<?xml version="1.0" encoding="utf-8"?>',
           '<!-- Generated by tools/gen_core_svd.py from the STM32F405/407 reference manual (RM0090).',
           '     Covers only the peripherals used by svd-gate rules. Apache-2.0. -->',
           '<device schemaVersion="1.1">', '  <name>STM32F407-core</name>', '  <version>1.0</version>',
           '  <description>STM32F405/407 subset for svd-gate</description>',
           '  <addressUnitBits>8</addressUnitBits>', '  <width>32</width>', '  <size>32</size>',
           '  <resetValue>0x00000000</resetValue>', '  <resetMask>0xFFFFFFFF</resetMask>', '  <peripherals>']
    for name, base, group, irqs, regs in periphs:
        derived = f' derivedFrom="{regs}"' if isinstance(regs, str) else ""
        out.append(f"    <peripheral{derived}>")
        out.append(f"      <name>{name}</name>")
        out.append(f"      <groupName>{group}</groupName>")
        out.append(f"      <baseAddress>0x{base:08X}</baseAddress>")
        for iname, num in irqs:
            out.append(f"      <interrupt><name>{iname}</name><value>{num}</value></interrupt>")
        if not isinstance(regs, str):
            out.append("      <registers>")
            for rname, off, reset, fields in regs:
                out.append("        <register>")
                out.append(f"          <name>{rname}</name>")
                out.append(f"          <addressOffset>0x{off:X}</addressOffset>")
                out.append("          <size>32</size>")
                out.append(f"          <resetValue>0x{reset:08X}</resetValue>")
                out.append("          <fields>")
                for fl in fields:
                    out.append("            <field>")
                    out.append(f"              <name>{escape(fl['name'])}</name>")
                    out.append(f"              <bitOffset>{fl['lsb']}</bitOffset>")
                    out.append(f"              <bitWidth>{fl['width']}</bitWidth>")
                    if fl["access"]:
                        out.append(f"              <access>{fl['access']}</access>")
                    if fl["mwv"]:
                        out.append(f"              <modifiedWriteValues>{fl['mwv']}</modifiedWriteValues>")
                    out.append("            </field>")
                out.append("          </fields>")
                out.append("        </register>")
            out.append("      </registers>")
        out.append("    </peripheral>")
    out += ["  </peripherals>", "</device>", ""]
    return "\n".join(out)


if __name__ == "__main__":
    dest = Path(sys.argv[1] if len(sys.argv) > 1 else
                Path(__file__).resolve().parents[1] / "src/svdgate/data/STM32F407-core.svd")
    dest.write_text(render([RCC, FLASH, *GPIO, *USART, *TIM, NVIC]))
    print(f"wrote {dest}")
