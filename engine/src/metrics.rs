//! Allocation-free microsecond latency histogram for hot-path stages.
//!
//! Records nanosecond samples into fixed logarithmic/linear buckets covering
//! `0 .. 100ms+` without heap allocation on the hot path.

use serde::Serialize;

/// Summary percentiles reported in microseconds.
#[derive(Debug, Clone, Copy, PartialEq, Serialize)]
pub struct LatencyPercentiles {
    pub count: u64,
    pub p50_us: f64,
    pub p95_us: f64,
    pub p99_us: f64,
    pub max_us: f64,
}

/// Fixed-bucket latency histogram (1us buckets up to 10,000us, plus 100us buckets up to 100ms).
#[derive(Clone)]
pub struct LatencyHistogram {
    fine_us: [u64; 10_000],   // 0..10ms at 1us resolution
    coarse_100us: [u64; 900], // 10ms..100ms at 100us resolution
    overflow: u64,            // >= 100ms
    count: u64,
    max_ns: u64,
}

impl Default for LatencyHistogram {
    fn default() -> Self {
        Self::new()
    }
}

impl LatencyHistogram {
    pub const fn new() -> Self {
        Self {
            fine_us: [0; 10_000],
            coarse_100us: [0; 900],
            overflow: 0,
            count: 0,
            max_ns: 0,
        }
    }

    /// Record one sample measured in nanoseconds (O(1), zero allocation).
    pub fn record_ns(&mut self, ns: u64) {
        self.count = self.count.saturating_add(1);
        if ns > self.max_ns {
            self.max_ns = ns;
        }
        let us = ns / 1_000;
        if let Some(slot) = self.fine_us.get_mut(us as usize) {
            *slot = slot.saturating_add(1);
        } else if us < 100_000 {
            let idx = ((us - 10_000) / 100) as usize;
            if let Some(slot) = self.coarse_100us.get_mut(idx) {
                *slot = slot.saturating_add(1);
            } else {
                self.overflow = self.overflow.saturating_add(1);
            }
        } else {
            self.overflow = self.overflow.saturating_add(1);
        }
    }

    fn quantile_us(&self, q: f64) -> f64 {
        if self.count == 0 {
            return 0.0;
        }
        let target = ((self.count as f64) * q).ceil().max(1.0) as u64;
        let mut cum = 0u64;
        for (i, &c) in self.fine_us.iter().enumerate() {
            cum = cum.saturating_add(c);
            if cum >= target {
                return i as f64;
            }
        }
        for (i, &c) in self.coarse_100us.iter().enumerate() {
            cum = cum.saturating_add(c);
            if cum >= target {
                return (10_000 + i * 100) as f64;
            }
        }
        (self.max_ns as f64) / 1_000.0
    }

    pub fn summary(&self) -> LatencyPercentiles {
        LatencyPercentiles {
            count: self.count,
            p50_us: self.quantile_us(0.50),
            p95_us: self.quantile_us(0.95),
            p99_us: self.quantile_us(0.99),
            max_us: (self.max_ns as f64) / 1_000.0,
        }
    }
}

/// Complete per-stage latency tracker matching DRP 5 (< 7ms internal budget).
#[derive(Default, Clone)]
pub struct StageLatencies {
    pub parse: LatencyHistogram,
    pub features: LatencyHistogram,
    pub inference: LatencyHistogram,
    pub risk_and_serialize: LatencyHistogram,
    pub total: LatencyHistogram,
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn histogram_reports_expected_percentiles() {
        let mut h = LatencyHistogram::new();
        for us in 1u64..=100 {
            h.record_ns(us * 1_000);
        }
        let s = h.summary();
        assert_eq!(s.count, 100);
        assert!((s.p50_us - 50.0).abs() <= 1.0);
        assert!((s.p95_us - 95.0).abs() <= 1.0);
        assert!((s.p99_us - 99.0).abs() <= 1.0);
        assert!((s.max_us - 100.0).abs() <= 1.0);
    }
}
