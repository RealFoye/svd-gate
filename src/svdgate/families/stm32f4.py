"""STM32F4 knowledge: clock tree, flash wait states, bus mapping.

Values come from the reference manuals (RM0090 for F405/407/415/417/42x/43x,
RM0368 for F401, RM0383 for F411, RM0390 for F446) and the datasheets. The
clock model reads the *final* RCC/FLASH register state, so it reports what the
firmware actually configured, not what a comment says. Bus and flash limits
are picked from the spec's ``device:`` (F405/407 when it is not recognised).
"""
from __future__ import annotations

from dataclasses import dataclass, field

from ..findings import FAIL, PASS, WARN, Finding
from ..state import RegisterFile

HSI_HZ = 16_000_000

# HPRE / PPRE encodings
_AHB_DIV = {0b1000: 2, 0b1001: 4, 0b1010: 8, 0b1011: 16, 0b1100: 64, 0b1101: 128, 0b1110: 256, 0b1111: 512}
_APB_DIV = {0b100: 2, 0b101: 4, 0b110: 8, 0b111: 16}

# Device limits (F405/407, VOS1, 2.7-3.6 V)
LIMITS = {
    "sysclk_max": 168_000_000,
    "pclk1_max": 42_000_000,
    "pclk2_max": 84_000_000,
    "vco_in_min": 1_000_000,
    "vco_in_max": 2_000_000,
    "vco_out_min": 100_000_000,
    "vco_out_max": 432_000_000,
    "pll48_max": 48_000_000,
}
# Flash wait states vs HCLK at 2.7-3.6 V (RM0090 table 10)
FLASH_WS_3V3 = [30_000_000, 60_000_000, 90_000_000, 120_000_000, 150_000_000, 168_000_000]

# Per-line overrides of LIMITS and the 2.7-3.6 V wait-state table: (part-number prefixes, label, limits, table)
_LINES = [
    (("STM32F401",), "STM32F401",
     {"sysclk_max": 84_000_000, "pclk1_max": 42_000_000, "pclk2_max": 84_000_000, "vco_out_min": 192_000_000},
     [30_000_000, 60_000_000, 84_000_000]),
    (("STM32F410", "STM32F411", "STM32F412", "STM32F413", "STM32F423"), "STM32F410/411/412/413",
     {"sysclk_max": 100_000_000, "pclk1_max": 50_000_000, "pclk2_max": 100_000_000},
     [30_000_000, 64_000_000, 90_000_000, 100_000_000]),
    (("STM32F427", "STM32F429", "STM32F437", "STM32F439", "STM32F446", "STM32F469", "STM32F479"),
     "STM32F42x/43x/446/469/479",
     {"sysclk_max": 180_000_000, "pclk1_max": 45_000_000, "pclk2_max": 90_000_000,
      # above these, the datasheets' operating conditions need over-drive mode (PWR_CR.ODEN/ODSWEN)
      "no_od": {"HCLK": 168_000_000, "PCLK1": 42_000_000, "PCLK2": 84_000_000}},
     [30_000_000, 60_000_000, 90_000_000, 120_000_000, 150_000_000, 180_000_000]),
]


def limits_for(device: str | None) -> tuple[str, dict, list[int]]:
    """(label, limits, flash wait-state table) for a part number such as ``STM32F411CE``."""
    d = (device or "").upper().replace("-", "")
    for prefixes, label, over, table in _LINES:
        if d.startswith(prefixes):
            return label, {**LIMITS, **over}, table
    return "STM32F405/407/415/417", dict(LIMITS), list(FLASH_WS_3V3)


def required_wait_states(hclk: float, table=FLASH_WS_3V3) -> int:
    for ws, top in enumerate(table):
        if hclk <= top:
            return ws
    return len(table)


@dataclass
class ClockTree:
    source: str
    sysclk: float
    hclk: float
    pclk1: float
    pclk2: float
    apb1_div: int
    apb2_div: int
    pll: dict = field(default_factory=dict)
    flash_latency: int | None = None

    @property
    def tim_apb1(self) -> float:
        return self.pclk1 * (1 if self.apb1_div == 1 else 2)

    @property
    def tim_apb2(self) -> float:
        return self.pclk2 * (1 if self.apb2_div == 1 else 2)

    def bus_clock(self, bus: str, timer: bool = False) -> float:
        bus = bus.upper()
        if bus.startswith("AHB"):
            return self.hclk
        if bus == "APB1":
            return self.tim_apb1 if timer else self.pclk1
        if bus == "APB2":
            return self.tim_apb2 if timer else self.pclk2
        raise ValueError(bus)

    def describe(self) -> str:
        s = f"SYSCLK {mhz(self.sysclk)} from {self.source}, HCLK {mhz(self.hclk)}, " \
            f"PCLK1 {mhz(self.pclk1)} (timers {mhz(self.tim_apb1)}), PCLK2 {mhz(self.pclk2)} " \
            f"(timers {mhz(self.tim_apb2)})"
        if self.flash_latency is not None:
            s += f", flash {self.flash_latency} WS"
        return s


def mhz(hz: float) -> str:
    return f"{hz / 1e6:.6g} MHz"


def _overdrive(rf: RegisterFile, over: str) -> Finding:
    """F42x/43x/446/469/479 above 168 MHz (or PCLK1 > 42 / PCLK2 > 84 MHz) need over-drive on."""
    why = f"{over}: needs over-drive mode (PWR_CR.ODEN and ODSWEN)"
    try:
        oden = rf.device.resolve("PWR.CR.ODEN")[1]
        odswen = rf.device.resolve("PWR.CR.ODSWEN")[1]
    except KeyError:
        return Finding(WARN, "clock.overdrive", "PWR.CR",
                       why + "; the SVD has no PWR_CR.ODEN/ODSWEN, so it was not checked")
    cr = rf.value("PWR.CR")
    on = bool(oden.get(cr) and odswen.get(cr))
    return Finding(PASS if on else FAIL, "clock.overdrive", "PWR.CR.ODSWEN", why, "ODEN=1 ODSWEN=1",
                   f"ODEN={oden.get(cr)} ODSWEN={odswen.get(cr)}",
                   None if on else "before raising the clocks (PWR clock on): set PWR_CR.ODEN, wait for "
                                   "PWR_CSR.ODRDY, set PWR_CR.ODSWEN, wait for ODSWRDY",
                   None if on else rf.last_writer("PWR.CR"))


def clock_tree(rf: RegisterFile, hse_hz: float | None = None, findings: list[Finding] | None = None,
               device: str | None = None) -> ClockTree:
    """Derive the clock tree from RCC state; append consistency findings.

    ``device`` (e.g. ``"STM32F411CE"``) selects the bus/flash limits; default F405/407.
    """
    fs = findings if findings is not None else []
    _label, L, ws_table = limits_for(device)
    cr = rf.value("RCC.CR")
    cfgr = rf.value("RCC.CFGR")
    pllcfgr = rf.value("RCC.PLLCFGR")
    dev = rf.device
    F = lambda path: dev.resolve(path)[1]  # noqa: E731

    hsion = F("RCC.CR.HSION").get(cr)
    hseon = F("RCC.CR.HSEON").get(cr)
    pllon = F("RCC.CR.PLLON").get(cr)
    sw = F("RCC.CFGR.SW").get(cfgr)
    hpre = F("RCC.CFGR.HPRE").get(cfgr)
    ppre1 = F("RCC.CFGR.PPRE1").get(cfgr)
    ppre2 = F("RCC.CFGR.PPRE2").get(cfgr)
    pllm = F("RCC.PLLCFGR.PLLM").get(pllcfgr)
    plln = F("RCC.PLLCFGR.PLLN").get(pllcfgr)
    pllp_enc = F("RCC.PLLCFGR.PLLP").get(pllcfgr)
    pllsrc = F("RCC.PLLCFGR.PLLSRC").get(pllcfgr)
    pllq = F("RCC.PLLCFGR.PLLQ").get(pllcfgr)
    pllp = 2 * (pllp_enc + 1)

    def need_hse(what: str):
        if hse_hz is None:
            fs.append(Finding(WARN, "clock.hse", "RCC.CR.HSEON",
                              f"{what} uses HSE but the spec gives no clocks.hse_hz; assuming 8 MHz",
                              fix="set clocks.hse_hz in the spec to the board crystal"))
            return 8_000_000
        return hse_hz

    pll = {}
    pll_src_hz = need_hse("PLL") if pllsrc else HSI_HZ
    pll_ok = pllm >= 2 and plln >= 2
    if pll_ok:
        vco_in = pll_src_hz / pllm
        vco = vco_in * plln
        pll = {"src": "HSE" if pllsrc else "HSI", "m": pllm, "n": plln, "p": pllp, "q": pllq,
               "vco_in": vco_in, "vco": vco, "p_out": vco / pllp, "q_out": vco / pllq if pllq >= 2 else None}

    if sw == 0:
        source, sysclk = "HSI", HSI_HZ
        if not hsion:
            fs.append(Finding(FAIL, "clock.source", "RCC.CR.HSION", "SYSCLK is HSI but HSI is switched off",
                              "1", "0", "keep RCC_CR.HSION set while HSI drives SYSCLK"))
    elif sw == 1:
        source, sysclk = "HSE", need_hse("SYSCLK")
        if not hseon:
            fs.append(Finding(FAIL, "clock.source", "RCC.CR.HSEON", "SYSCLK is HSE but HSE is off",
                              "1", "0", "set RCC_CR.HSEON and wait for HSERDY before switching SW"))
    elif sw == 2:
        source = "PLL"
        if not pll_ok:
            fs.append(Finding(FAIL, "clock.pll", "RCC.PLLCFGR", f"PLL selected but PLLM={pllm}, PLLN={plln} invalid",
                              "PLLM 2..63, PLLN 50..432", f"PLLM={pllm} PLLN={plln}"))
            sysclk = HSI_HZ
        else:
            sysclk = pll["p_out"]
        if not pllon:
            fs.append(Finding(FAIL, "clock.pll", "RCC.CR.PLLON", "SYSCLK is PLL but PLLON=0",
                              "1", "0", "set RCC_CR.PLLON and wait for PLLRDY before switching SW to PLL"))
        if pllsrc and not hseon:
            fs.append(Finding(FAIL, "clock.pll", "RCC.CR.HSEON", "PLL source is HSE but HSE is off",
                              "1", "0", "set RCC_CR.HSEON and wait for HSERDY before enabling the PLL"))
    else:
        source, sysclk = "invalid", HSI_HZ
        fs.append(Finding(FAIL, "clock.source", "RCC.CFGR.SW", "SW=0b11 is not allowed", "0..2", "3"))

    if pll and (sw == 2 or pllon):
        checks = [
            (2 <= pllm <= 63, "PLLM", f"{pllm}", "2..63"),
            (50 <= plln <= 432, "PLLN", f"{plln}", "50..432"),
            (L["vco_in_min"] <= pll["vco_in"] <= L["vco_in_max"], "PLLM",
             f"VCO input {mhz(pll['vco_in'])}", "1-2 MHz (2 MHz recommended)"),
            (L["vco_out_min"] <= pll["vco"] <= L["vco_out_max"], "PLLN",
             f"VCO {mhz(pll['vco'])}", f"{L['vco_out_min'] / 1e6:g}-{L['vco_out_max'] / 1e6:g} MHz"),
        ]
        for ok, fld, act, exp in checks:
            fs.append(Finding(PASS if ok else FAIL, "clock.pll", f"RCC.PLLCFGR.{fld}",
                              f"PLL {fld} {'within' if ok else 'outside'} limits", exp, act))
        if pll.get("q_out") and pll["q_out"] > L["pll48_max"] * 1.0001:
            fs.append(Finding(WARN, "clock.pll", "RCC.PLLCFGR.PLLQ",
                              f"PLL48CK {mhz(pll['q_out'])} exceeds 48 MHz (USB/SDIO/RNG need <= 48 MHz)",
                              "<= 48 MHz", mhz(pll["q_out"])))

    hdiv = _AHB_DIV.get(hpre, 1)
    a1 = _APB_DIV.get(ppre1, 1)
    a2 = _APB_DIV.get(ppre2, 1)
    hclk = sysclk / hdiv
    tree = ClockTree(source=source, sysclk=sysclk, hclk=hclk, pclk1=hclk / a1, pclk2=hclk / a2,
                     apb1_div=a1, apb2_div=a2, pll=pll)

    for name, val, lim, fld in (("SYSCLK", sysclk, L["sysclk_max"], "RCC.CFGR.SW"),
                                ("PCLK1", tree.pclk1, L["pclk1_max"], "RCC.CFGR.PPRE1"),
                                ("PCLK2", tree.pclk2, L["pclk2_max"], "RCC.CFGR.PPRE2")):
        ok = val <= lim * 1.0001
        fix = None
        if not ok and name == "PCLK1":
            need = next((d for d in (2, 4, 8, 16) if hclk / d <= lim), 16)
            fix = f"set PPRE1 so APB1 = HCLK/{need} ({mhz(hclk / need)})"
        elif not ok and name == "PCLK2":
            need = next((d for d in (2, 4, 8, 16) if hclk / d <= lim), 16)
            fix = f"set PPRE2 so APB2 = HCLK/{need} ({mhz(hclk / need)})"
        fs.append(Finding(PASS if ok else FAIL, "clock.limit", fld, f"{name} {mhz(val)} vs max {mhz(lim)}",
                          f"<= {mhz(lim)}", mhz(val), fix))

    no_od = L.get("no_od") or {}
    over = [f"{n} {mhz(v)} > {mhz(no_od[n])}" for n, v in (("HCLK", hclk), ("PCLK1", tree.pclk1),
                                                           ("PCLK2", tree.pclk2))
            if n in no_od and v > no_od[n] * 1.0001]
    if over:
        fs.append(_overdrive(rf, ", ".join(over)))

    if dev.has_peripheral("FLASH") and dev.peripheral("FLASH").has_register("ACR"):
        lat = dev.resolve("FLASH.ACR.LATENCY")[1].get(rf.value("FLASH.ACR"))
        tree.flash_latency = lat
        need = required_wait_states(hclk, ws_table)
        ok = lat >= need
        fs.append(Finding(PASS if ok else FAIL, "clock.flash_latency", "FLASH.ACR.LATENCY",
                          f"flash latency {lat} WS for HCLK {mhz(hclk)}" +
                          ("" if ok else "; the CPU will fetch garbage on silicon (simulators ignore this)"),
                          f">= {need}", str(lat),
                          None if ok else f"write FLASH_ACR.LATENCY={need} *before* switching SYSCLK up",
                          rf.last_writer("FLASH.ACR")))
    return tree
