use crate::device::{Device, WriteEffect};
use crate::regram::RegRam;
use emu_core::ClockDomain;

// ------------------------------------------------------------------ RTC controller
/// Reset causes (RTC_CNTL_RESET_CAUSE_PROCPU), as the ROM prints them.
pub const RST_POWERON: u32 = 1; pub const RST_SW_SYS: u32 = 3; pub const RST_RTCWDT_SYS: u32 = 9; pub const RST_SW_CPU: u32 = 12;
pub const RST_RTCWDT_CPU: u32 = 13; pub const RST_RTCWDT_RTC: u32 = 16; pub const RST_DEEPSLEEP: u32 = 5;

/// espSim: a deep sleep in progress and what ends it (S3 register layout, IDF v5.5 rtc_cntl_reg.h,
/// rtc_io_reg.h, soc/rtc.h). The chip wakes through the ROM with reset cause DEEPSLEEP_RESET and
/// RTC_CNTL_SLP_WAKEUP_CAUSE_REG set (bit 0 ext0, bit 1 ext1, bit 3 timer).
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct DeepSleep {
    /// ext0: RTC GPIO (= GPIO on the S3) and the level that wakes
    pub ext0: Option<(u8, bool)>,
    /// ext1: GPIO mask and mode (true: any pin high, false: all pins low)
    pub ext1: Option<(u32, bool)>,
    /// RTC timer target in slow-clock ticks
    pub timer: Option<u64>,
    /// espSim: GPIO wake (light sleep only; the pins armed with gpio_wakeup_enable: `RtcCntl::gpio_wake_now`)
    pub gpio: bool,
    /// espSim: UART wake (light sleep only): bit 0 UART0, bit 1 UART1 (`RtcCntl::uart_wake_now`)
    pub uart: u8,
}
pub fn reset_cause_name(c: u32) -> &'static str {
    match c { 1 => "POWERON", 3 => "RTC_SW_SYS_RESET", 5 => "DEEPSLEEP", 7 => "TG0WDT_SYS_RESET", 8 => "TG1WDT_SYS_RESET", 9 => "RTCWDT_SYS_RESET", 11 => "TG0WDT_CPU_RESET",
            12 => "RTC_SW_CPU_RESET", 13 => "RTCWDT_CPU_RESET", 15 => "RTCWDT_BROWN_OUT_RESET", 16 => "RTCWDT_RTC_RESET", 17 => "TG1WDT_CPU_RESET", 18 => "SUPER_WDT_RESET", _ => "?" }
}

/// RTC_CNTL: reset control, slow-clock time and the RTC watchdog.
/// WDTCONFIG0..WDTWPROTECT live at 0x98..0xb0 on S3 and 0x90..0xa8 on C3.
/// `esp_restart()` on ESP-IDF 5.x arms this watchdog and spins until it resets the chip.
pub struct RtcCntl { pub ram: RegRam, pub slow_ticks: u64, pub time_latch: u64, pub sw_reset: bool, pub reset_cause: u32,
                     wdt_base: u32, wdt_count: u64, wdt_stage: usize, wdt_unlocked: bool,
                     /// S3 only: the SENS block at +0x800 converts on SAR_MEAS1_START (see `sens_meas`); the chip refreshes
                     /// `now_cycles` before each access so a waveform source is sampled at the right emulated time.
                     pub sens_adc: bool, pub analog: crate::analog::AnalogInputs, pub now_cycles: u64,
                     /// espSim: deep sleep in progress, and how many times the chip went to sleep
                     pub deep_sleep: Option<DeepSleep>, pub deep_sleeps: u64,
                     /// espSim: a light sleep in progress (the same wake sources; the chip carries on, no reset)
                     pub light_sleep: Option<DeepSleep>, pub light_sleeps: u64,
                     /// espSim: a pin armed for GPIO wake is at its level now (the chip's GPIO model sets it)
                     pub gpio_wake_now: bool,
                     /// espSim: a UART armed for wake received a byte since the sleep began (the chip sets it)
                     pub uart_wake_now: bool }
impl RtcCntl {
    pub fn preset_after_bootloader(&mut self) { self.ram.write(0xc0, 0xFFD7_0028); self.ram.write(0xc4, 0xFF0F_00F0); }
    fn request_reset(&mut self, cause: u32) { if !self.sw_reset { self.sw_reset = true; self.reset_cause = cause; } }
    /// Advance the watchdog by RTC slow-clock ticks.
    pub fn wdt_tick(&mut self, ticks: u64) {
        let conf0 = self.ram.read(self.wdt_base);
        if conf0 & (1 << 31) == 0 { return; }
        // WDTCONFIG0.PAUSE_IN_SLP (bit 9): no counting while asleep (ESP-IDF's light-sleep safety net counts awake time)
        if conf0 & (1 << 9) != 0 && (self.light_sleep.is_some() || self.deep_sleep.is_some()) { return; }
        self.wdt_count += ticks;
        while self.wdt_stage < 4 {
            let timeout = self.ram.read(self.wdt_base + 4 + 4 * self.wdt_stage as u32) as u64;
            let action = (conf0 >> (28 - 3 * self.wdt_stage as u32)) & 7;
            if action == 0 { self.wdt_stage += 1; continue; }              // stage disabled: skip
            if self.wdt_count < timeout { break; }
            self.wdt_count = 0; self.wdt_stage += 1;
            match action {
                1 => { self.ram.write(0x44, self.ram.read(0x44) | (1 << 3)); }   // INT_RAW.WDT
                2 => self.request_reset(RST_RTCWDT_CPU),
                3 => self.request_reset(RST_RTCWDT_SYS),
                4 => self.request_reset(RST_RTCWDT_RTC),
                _ => {}
            }
            if self.sw_reset { break; }
        }
        if self.wdt_stage >= 4 { self.wdt_stage = 0; }
    }
    pub fn new() -> Self { let mut r = Self::with_wdt_base(0x98); r.sens_adc = true; r }
    pub fn new_c3() -> Self { Self::with_wdt_base(0x90) }
    pub fn with_wdt_base(wdt_base: u32) -> Self {
        let mut r = RtcCntl { ram: RegRam::new(), slow_ticks: 0, time_latch: 0, sw_reset: false, reset_cause: RST_POWERON, wdt_base, wdt_count: 0, wdt_stage: 0, wdt_unlocked: false,
                              sens_adc: false, analog: crate::analog::AnalogInputs::new(240_000_000), now_cycles: 0,
                              deep_sleep: None, deep_sleeps: 0, light_sleep: None, light_sleeps: 0, gpio_wake_now: false, uart_wake_now: false };
        r.ram.write(0x38, 1 | (1 << 6));           // RESET_STATE: reset cause POWERON for both CPUs
        r.ram.write(0x74, 0);                        // CLK_CONF
        r
    }
    pub fn read(&mut self, off: u32) -> u32 {
        match off {
            0x10 => self.time_latch as u32, 0x14 => (self.time_latch >> 32) as u32,
            0xc => self.ram.read(off) | (1 << 30),  // TIME_UPDATE: valid
            0x1fc => 0x2007270,
            0x850 => (self.ram.read(off) & !0x1ff) | (1 << 8) | 0x80,   // SENS_SAR_TSENS_CTRL (SENS block at +0x800): TSENS_READY, raw ~ room temperature
            _ => self.ram.read(off),
        }
    }
    pub fn write(&mut self, off: u32, v: u32) {
        let wdt = self.wdt_base;
        match off {
            0x0 => { if v & (1 << 31) != 0 { self.request_reset(RST_SW_SYS); } else if v & (1 << 5) != 0 { self.request_reset(RST_SW_CPU); } self.ram.write(off, v & !((1 << 31) | (1 << 5))); }   // OPTIONS0.SW_SYS_RST / SW_PROCPU_RST
            0xc => { if v & (1 << 31) != 0 { self.time_latch = self.slow_ticks; } self.ram.write(off, v); }
            0x18 if v & (1 << 31) != 0 => { self.ram.write(off, v & !(1 << 31)); self.enter_sleep(); }     // STATE0.SLEEP_EN
            0x4c => { self.ram.write(0x44, self.ram.read(0x44) & !v); }    // INT_CLR: write 1 to clear INT_RAW
            0x80c | 0x830 if self.sens_adc => self.sens_meas(off, v),
            _ if off == wdt + 0x18 => { self.wdt_unlocked = v == 0x50D8_3AA1; self.ram.write(off, v); }
            _ if (wdt..=wdt + 0x10).contains(&off) => { if self.wdt_unlocked { if off == wdt && (v ^ self.ram.read(wdt)) & (1 << 31) != 0 { self.wdt_count = 0; self.wdt_stage = 0; } self.ram.write(off, v); } }
            _ if off == wdt + 0x14 => { if self.wdt_unlocked && v & (1 << 31) != 0 { self.wdt_count = 0; self.wdt_stage = 0; } }   // WDTFEED
            _ => self.ram.write(off, v),
        }
    }
}

impl RtcCntl {
    /// SLEEP_EN: a deep sleep when the digital domain powers down (DIG_PWC.DG_WRAP_PD_EN), otherwise
    /// a light sleep, which wakes at once (the model has no low-power clock domain to stop).
    fn enter_sleep(&mut self) {
        let ena = self.ram.read(0x3c) >> 15;                         // WAKEUP_STATE.WAKEUP_ENA
        let conf = self.ram.read(0x64);                              // EXT_WAKEUP_CONF
        let ext0 = (ena & 1 != 0).then(|| (((self.ram.read(0x4dc) >> 27) & 0x1f) as u8, conf & (1 << 30) != 0));  // RTC_IO_EXT_WAKEUP0.SEL
        let ext1 = (ena & 2 != 0).then(|| (self.ram.read(0xe0) & 0x3f_ffff, conf & (1 << 31) != 0));
        let timer = (ena & 8 != 0).then(|| self.ram.read(0x4) as u64 | ((self.ram.read(0x8) & 0xffff) as u64) << 32);
        if self.ram.read(0x90) & (1 << 31) == 0 {
            // espSim: a light sleep lasts until one of its sources fires (the timer, ext0/ext1); with only sources
            // the model does not have (GPIO, UART, touch...), it wakes at once rather than never
            let gpio = ena & 4 != 0;                                 // RTC_GPIO_TRIG_EN
            let uart = ((ena >> 6) & 3) as u8;                       // RTC_UART0_TRIG_EN, RTC_UART1_TRIG_EN
            if ext0.is_none() && ext1.is_none() && timer.is_none() && !gpio && uart == 0 {
                self.ram.write(0x44, self.ram.read(0x44) | 1);       // INT_RAW.SLP_WAKEUP
                return;
            }
            self.light_sleep = Some(DeepSleep { ext0, ext1, timer, gpio, uart });
            self.light_sleeps += 1;
            return;
        }
        self.deep_sleep = Some(DeepSleep { ext0, ext1, timer, gpio: false, uart: 0 });
        self.deep_sleeps += 1;
    }

    /// During a deep sleep: wake (reset through the ROM) when a source fires. `gpio_in` holds the
    /// pad levels. Returns true when the chip woke.
    pub fn sleep_check(&mut self, gpio_in: u64) -> bool {
        let light = self.deep_sleep.is_none();
        let Some(ds) = self.deep_sleep.or(self.light_sleep) else { return false };
        let mut cause = 0;
        if let Some((pin, level)) = ds.ext0 { if ((gpio_in >> pin) & 1 != 0) == level { cause |= 1; } }
        if let Some((mask, any_high)) = ds.ext1 {
            let high = gpio_in as u32 & mask;
            if mask != 0 && (if any_high { high != 0 } else { high == 0 }) { cause |= 2; }
        }
        if let Some(t) = ds.timer { if self.slow_ticks >= t { cause |= 8; } }
        if ds.gpio && self.gpio_wake_now { cause |= 4; }
        if ds.uart != 0 && self.uart_wake_now { cause |= (ds.uart as u32) << 6; }
        if cause == 0 { return false; }
        self.ram.write(0x130, cause);                                // SLP_WAKEUP_CAUSE
        if light {                                                   // the CPU carries on where it slept
            self.light_sleep = None;
            self.ram.write(0x44, self.ram.read(0x44) | 1);           // INT_RAW.SLP_WAKEUP
            return true;
        }
        self.deep_sleep = None;
        self.request_reset(RST_DEEPSLEEP);
        true
    }

    /// The 12-bit ADC1 code a typical S3 gives for `volts` at `atten`: the inverse of the IDF 4.4
    /// calibration in `sar_adc` (the code whose calibrated reading is nearest), saturating at 4095, so
    /// analogReadMilliVolts() on the firmware reports the injected voltage to within a code.
    /// Noise, INL beyond Espressif's fitted curve and chip-to-chip spread are not modelled.
    pub fn s3_adc_code(volts: f32, atten: u32) -> u32 {
        crate::sar_adc::voltage_code(volts, atten, crate::sar_adc::Calibration::S3Adc1)
    }
    /// SENS_SAR_MEAS1_CTRL2 (IDF adc_ll_rtc_start_convert / _convert_is_done / _get_convert_value):
    /// EN_PAD [30:19] picks the ADC1 channel, START [17] rising runs one conversion, DONE [16]
    /// and DATA [15:0] carry the result. ADC1 channel n is GPIO n+1 on the S3; the channel's
    /// attenuation is SENS_SAR_ATTEN1 (+0x814) bits [2n+1:2n]. ADC2 uses CTRL2 +0x830,
    /// ATTEN2 +0x838 and GPIO n+11. Both convert instantaneously.
    fn sens_meas(&mut self, off: u32, v: u32) {
        let prev = self.ram.read(off);
        let out = crate::sar_adc::sens_oneshot(prev, v & !0xffff, || {
            let pads = (v >> 19) & 0xfff;
            let code = if pads == 0 { 0 } else {
                let ch = pads.trailing_zeros();
                let adc2 = off == 0x830;
                let atten = (self.ram.read(if adc2 { 0x838 } else { 0x814 }) >> (2 * ch)) & 3;
                if ch >= 10 { 0 } else {
                    self.analog.convert(ch as u8 + if adc2 { 11 } else { 1 }, self.now_cycles, |v| {
                        if adc2 { crate::sar_adc::voltage_code(v, atten, crate::sar_adc::Calibration::S3Adc2) }
                        else { Self::s3_adc_code(v, atten) }
                    })
                }
            };
            (1 << 16) | code
        });
        self.ram.write(off, out);
    }
}

impl Default for RtcCntl { fn default() -> Self { Self::new() } }

impl Device for RtcCntl {
    fn read(&mut self, off: u32) -> u32 { RtcCntl::read(self, off) }
    fn write(&mut self, off: u32, v: u32) -> WriteEffect { RtcCntl::write(self, off, v); WriteEffect::NONE }
    fn clock(&self) -> Option<ClockDomain> { Some(ClockDomain::RtcSlow) }
    fn tick(&mut self, ticks: u64) { self.slow_ticks += ticks; self.wdt_tick(ticks); }
}

#[cfg(test)]
mod sleep_tests {
    use super::*;
    #[test]
    fn deep_sleep_wakes_on_ext0_and_timer_and_light_sleep_returns() {
        let mut r = RtcCntl::new();
        r.write(0x3c, 1 << 15);                       // WAKEUP_ENA: ext0
        r.write(0x4dc, 15 << 27);                     // RTC_IO_EXT_WAKEUP0.SEL = GPIO15
        r.write(0x64, 0);                             // wake on low
        r.write(0x90, 1 << 31);                       // DG_WRAP_PD_EN: deep sleep
        r.write(0x18, 1 << 31);                       // SLEEP_EN
        assert!(r.deep_sleep.is_some());
        assert!(!r.sleep_check(1 << 15), "button released: keep sleeping");
        assert!(r.sleep_check(0));
        assert_eq!((r.read(0x130), r.reset_cause, r.sw_reset), (1, RST_DEEPSLEEP, true));
        let mut t = RtcCntl::new();
        t.write(0x3c, 8 << 15); t.write(0x4, 1000); t.write(0x8, 1 << 16); t.write(0x90, 1 << 31); t.write(0x18, 1 << 31);
        t.slow_ticks = 999; assert!(!t.sleep_check(0));
        t.slow_ticks = 1000; assert!(t.sleep_check(0)); assert_eq!(t.read(0x130), 8);
        let mut l = RtcCntl::new();
        l.write(0x18, 1 << 31);                       // no DG_WRAP_PD_EN: light sleep
        assert!(l.deep_sleep.is_none() && l.read(0x44) & 1 == 1);
    }
}
