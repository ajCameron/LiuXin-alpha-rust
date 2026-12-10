//! Python-independent column storage and directed relation indexes.
use indexmap::IndexMap;
use std::collections::{BTreeMap, BTreeSet, HashMap};
use std::hash::Hash;

/// Column slots distinguish missing keys from present null values.
pub struct Table<K, V> {
    pub columns: BTreeMap<String, Vec<Option<V>>>,
    pub positions: HashMap<K, usize>,
    pub order: Vec<K>,
    layouts: Vec<Vec<String>>,
    layout_ids: BTreeMap<Vec<String>, usize>,
    row_layouts: Vec<usize>,
    free: Vec<usize>,
    slots: usize,
}

impl<K, V> Default for Table<K, V> {
    fn default() -> Self {
        Self {
            columns: BTreeMap::new(),
            positions: HashMap::new(),
            order: Vec::new(),
            layouts: Vec::new(),
            layout_ids: BTreeMap::new(),
            row_layouts: Vec::new(),
            free: Vec::new(),
            slots: 0,
        }
    }
}

impl<K: Ord + Hash + Clone, V> Table<K, V> {
    pub fn put(&mut self, id: K, row: Vec<(String, V)>, duplicate: bool) {
        let keys: Vec<String> = row.iter().map(|(key, _)| key.clone()).collect();
        let layout = if let Some(&layout) = self.layout_ids.get(&keys) {
            layout
        } else {
            let layout = self.layouts.len();
            self.layouts.push(keys.clone());
            self.layout_ids.insert(keys, layout);
            layout
        };
        let slot = if let Some(&slot) = self.positions.get(&id) {
            for column in self.columns.values_mut() {
                column[slot] = None;
            }
            if duplicate {
                self.order
                    .insert(self.order.partition_point(|key| key <= &id), id);
            }
            slot
        } else {
            let slot = self.free.pop().unwrap_or_else(|| {
                let slot = self.slots;
                self.slots += 1;
                self.row_layouts.push(layout);
                for column in self.columns.values_mut() {
                    column.push(None);
                }
                slot
            });
            self.positions.insert(id.clone(), slot);
            self.order
                .insert(self.order.partition_point(|key| key <= &id), id);
            slot
        };
        self.row_layouts[slot] = layout;
        for (name, value) in row {
            self.columns
                .entry(name)
                .or_insert_with(|| (0..self.slots).map(|_| None).collect())[slot] = Some(value);
        }
    }

    pub fn get(&self, id: &K, column: &str) -> Option<&V> {
        let slot = self.positions.get(id)?;
        self.columns.get(column)?[*slot].as_ref()
    }

    pub fn row(&self, id: &K) -> Option<Vec<(&str, &V)>> {
        let slot = *self.positions.get(id)?;
        Some(
            self.layouts[self.row_layouts[slot]]
                .iter()
                .filter_map(|name| {
                    self.columns[name][slot]
                        .as_ref()
                        .map(|value| (name.as_str(), value))
                })
                .collect(),
        )
    }

    pub fn remove(&mut self, id: &K, all_occurrences: bool) {
        if let Some(slot) = self.positions.remove(id) {
            for column in self.columns.values_mut() {
                column[slot] = None;
            }
            self.free.push(slot);
        }
        if all_occurrences {
            self.order.retain(|key| key != id);
        } else if let Ok(position) = self.order.binary_search(id) {
            self.order.remove(position);
        }
    }
}

/// Sequence numbers identify records, preserving duplicate physical pairs.
pub struct Links<K, R> {
    pub records: BTreeMap<usize, R>,
    pub sources: IndexMap<K, BTreeSet<usize>>,
    pub destinations: IndexMap<K, BTreeSet<usize>>,
    pub pairs: IndexMap<(K, K), BTreeSet<usize>>,
}

impl<K, R> Default for Links<K, R> {
    fn default() -> Self {
        Self {
            records: BTreeMap::new(),
            sources: IndexMap::new(),
            destinations: IndexMap::new(),
            pairs: IndexMap::new(),
        }
    }
}

impl<K: Ord + Hash + Clone, R> Links<K, R> {
    pub fn insert(&mut self, sequence: usize, src: K, dst: K, record: R) {
        self.sources
            .entry(src.clone())
            .or_default()
            .insert(sequence);
        self.destinations
            .entry(dst.clone())
            .or_default()
            .insert(sequence);
        self.pairs.entry((src, dst)).or_default().insert(sequence);
        self.records.insert(sequence, record);
    }

    pub fn remove(&mut self, sequence: usize, src: &K, dst: &K) {
        fn drop_key<K: Ord + Hash>(index: &mut IndexMap<K, BTreeSet<usize>>, key: &K, seq: usize) {
            if let Some(bucket) = index.get_mut(key) {
                bucket.remove(&seq);
                if bucket.is_empty() {
                    index.shift_remove(key);
                }
            }
        }
        drop_key(&mut self.sources, src, sequence);
        drop_key(&mut self.destinations, dst, sequence);
        drop_key(&mut self.pairs, &(src.clone(), dst.clone()), sequence);
        self.records.remove(&sequence);
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn duplicate_order_replacement_and_slot_reuse() {
        let mut table = Table::default();
        table.put(9, vec![("name".into(), "first")], true);
        table.put(2, vec![("extra".into(), "value")], true);
        table.put(9, vec![("name".into(), "last")], true);
        assert_eq!(table.order, [2, 9, 9]);
        assert_eq!(table.get(&9, "name"), Some(&"last"));
        table.remove(&9, true);
        table.put(7, vec![("new".into(), "seven")], false);
        assert_eq!(table.order, [2, 7]);
        assert_eq!(table.get(&7, "name"), None);
        assert_eq!(table.slots, 2);
    }

    #[test]
    fn directed_links_keep_duplicates_and_remove_all_indexes() {
        let mut links = Links::default();
        links.insert(4, 1, 2, "a");
        links.insert(8, 1, 2, "b");
        links.insert(3, 2, 1, "reverse");
        assert_eq!(links.pairs[&(1, 2)].len(), 2);
        links.remove(4, &1, &2);
        assert_eq!(links.sources[&1], BTreeSet::from([8]));
        links.remove(8, &1, &2);
        assert!(!links.sources.contains_key(&1));
        assert!(!links.destinations.contains_key(&2));
        assert!(!links.pairs.contains_key(&(1, 2)));
        assert_eq!(links.records.len(), 1);
    }
}
