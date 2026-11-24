//! `--gdb`: breakpoints and single steps for espSim's GDB server. A stop pauses the run (the web loop keeps
//! serving) instead of ending it; the server reads registers and memory, then continues or steps.
use crate::observe::{Ctx, Observer, Wants};
use crate::soc::{Soc, Stop};
use std::collections::HashSet;
use std::sync::{Arc, Mutex};

#[derive(Default, Debug)]
pub struct GdbCtl {
    /// breakpoint addresses (any core)
    pub breaks: HashSet<u32>,
    /// single-stepping this core: stop at its next instruction
    pub step: Option<usize>,
    /// the instruction to let pass once on that core (the one a stop happened at)
    pub skip: Option<(usize, u32)>,
    /// where the last stop happened (core, pc)
    pub stopped: Option<(usize, u32)>,
}

pub struct GdbStops { pub ctl: Arc<Mutex<GdbCtl>> }

impl<S: Soc> Observer<S> for GdbStops {
    fn name(&self) -> &'static str { "gdb" }
    fn wants(&self) -> Wants { Wants::INSN }
    fn on_insn(&mut self, _cx: &Ctx, core: usize, _cpu: &S::Core, _bus: &mut S::Bus, pc: u32) -> Option<Stop> {
        let mut c = self.ctl.lock().unwrap();
        if let Some((sc, spc)) = c.skip {
            if sc == core && spc == pc { c.skip = None; return None; }
        }
        // a step stops at the core's next instruction once the one it started from has passed
        let stepping = c.step == Some(core) && c.skip.is_none();
        if stepping || c.breaks.contains(&pc) {
            c.step = None;
            c.stopped = Some((core, pc));
            return Some(Stop::Breakpoint(pc));
        }
        None
    }
}
