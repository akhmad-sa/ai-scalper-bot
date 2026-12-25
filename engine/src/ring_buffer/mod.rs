//! Fixed-capacity pre-allocated ring buffer for hot-path per-symbol streams.

/// Allocation-free (after `new`) FIFO ring buffer retaining the latest `capacity` items.
#[derive(Debug, Clone)]
pub struct RingBuffer<T: Copy> {
    buf: Vec<T>,
    head: usize,
    len: usize,
    capacity: usize,
}

impl<T: Copy + Default> RingBuffer<T> {
    /// Allocate storage for `capacity` elements upfront (minimum 1).
    pub fn with_capacity(capacity: usize) -> Self {
        let cap = capacity.max(1);
        Self {
            buf: vec![T::default(); cap],
            head: 0,
            len: 0,
            capacity: cap,
        }
    }

    /// Push a value in O(1), overwriting the oldest entry when full.
    pub fn push(&mut self, value: T) {
        if let Some(slot) = self.buf.get_mut(self.head) {
            *slot = value;
        }
        self.head = (self.head + 1) % self.capacity;
        if self.len < self.capacity {
            self.len += 1;
        }
    }

    /// Return the element `offset` positions back from the newest (`0` = latest).
    pub fn get_back(&self, offset: usize) -> Option<T> {
        if offset >= self.len {
            return None;
        }
        let idx = (self.head + self.capacity - 1 - offset) % self.capacity;
        self.buf.get(idx).copied()
    }

    pub fn latest(&self) -> Option<T> {
        self.get_back(0)
    }

    pub fn len(&self) -> usize {
        self.len
    }

    pub fn is_empty(&self) -> bool {
        self.len == 0
    }

    pub fn clear(&mut self) {
        self.head = 0;
        self.len = 0;
    }

    /// Iterate from oldest to newest without allocating.
    pub fn iter_oldest_first(&self) -> impl Iterator<Item = T> + '_ {
        let start = (self.head + self.capacity - self.len) % self.capacity;
        (0..self.len).filter_map(move |i| self.buf.get((start + i) % self.capacity).copied())
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn ring_buffer_overwrites_oldest_in_order() {
        let mut rb = RingBuffer::<i32>::with_capacity(3);
        assert!(rb.is_empty());
        rb.push(10);
        rb.push(20);
        rb.push(30);
        rb.push(40);
        assert_eq!(rb.len(), 3);
        assert_eq!(rb.latest(), Some(40));
        assert_eq!(rb.get_back(2), Some(20));
        let ordered: Vec<i32> = rb.iter_oldest_first().collect();
        assert_eq!(ordered, vec![20, 30, 40]);
    }
}
