//! CPython bindings. All Python comparison, copying and driver interaction holds the GIL.
use indexmap::IndexMap;
use liuxin_cache_core::{Links, Table};
use num_bigint::BigInt;
use pyo3::IntoPyObjectExt;
use pyo3::class::gc::{PyTraverseError, PyVisit};
use pyo3::exceptions::{PyKeyError, PyValueError};
use pyo3::prelude::*;
use pyo3::types::{PyBool, PyBytes, PyDict, PyFloat, PyInt, PyList, PyString, PyTuple};
use std::collections::{BTreeMap, BTreeSet, HashMap};

#[derive(Default)]
enum Value {
    #[default]
    Null,
    Bool(bool),
    Int(BigInt),
    Float(f64),
    Text(String),
    Bytes(Vec<u8>),
    Tuple(Vec<Value>),
    Object(Py<PyAny>),
}
impl Value {
    fn read(value: &Bound<'_, PyAny>) -> PyResult<Self> {
        if value.is_none() {
            return Ok(Self::Null);
        }
        if value.is_exact_instance_of::<PyBool>() {
            return Ok(Self::Bool(value.extract()?));
        }
        if value.is_exact_instance_of::<PyInt>() {
            return Ok(Self::Int(value.extract()?));
        }
        if value.is_exact_instance_of::<PyFloat>() {
            let number: f64 = value.extract()?;
            // Python dictionaries give NaNs identity-sensitive behavior.
            if !number.is_nan() {
                return Ok(Self::Float(number));
            }
        }
        if value.is_exact_instance_of::<PyString>() {
            if let Ok(text) = value.extract::<String>() {
                return Ok(Self::Text(text));
            }
        }
        if value.is_exact_instance_of::<PyBytes>() {
            return Ok(Self::Bytes(value.extract()?));
        }
        if value.is_exact_instance_of::<PyTuple>() {
            return Ok(Self::Tuple(
                value
                    .cast::<PyTuple>()?
                    .iter()
                    .map(|item| Self::read(&item))
                    .collect::<PyResult<_>>()?,
            ));
        }
        Ok(Self::Object(value.clone().unbind()))
    }
    fn object(&self, py: Python<'_>) -> PyResult<Py<PyAny>> {
        match self {
            Self::Null => Ok(py.None()),
            Self::Bool(v) => v.into_py_any(py),
            Self::Int(v) => v.into_py_any(py),
            Self::Float(v) => v.into_py_any(py),
            Self::Text(v) => v.into_py_any(py),
            Self::Bytes(v) => Ok(PyBytes::new(py, v).into_any().unbind()),
            Self::Tuple(v) => Ok(PyTuple::new(
                py,
                v.iter()
                    .map(|item| item.object(py))
                    .collect::<PyResult<Vec<_>>>()?,
            )?
            .into_any()
            .unbind()),
            Self::Object(v) => Ok(v.clone_ref(py)),
        }
    }
    fn equals(&self, py: Python<'_>, other: &Self) -> PyResult<bool> {
        match (self, other) {
            (Self::Null, Self::Null) => Ok(true),
            (Self::Text(a), Self::Text(b)) => Ok(a == b),
            (Self::Bytes(a), Self::Bytes(b)) => Ok(a == b),
            (Self::Int(a), Self::Int(b)) => Ok(a == b),
            (Self::Float(a), Self::Float(b)) => Ok(a == b),
            _ => {
                let a = self.object(py)?;
                let b = other.object(py)?;
                Ok(a.bind(py).is(b.bind(py)) || a.bind(py).eq(b.bind(py))?)
            }
        }
    }
    fn traverse(&self, visit: &PyVisit<'_>) -> Result<(), PyTraverseError> {
        match self {
            Self::Object(value) => visit.call(value),
            Self::Tuple(values) => {
                for value in values {
                    value.traverse(visit)?;
                }
                Ok(())
            }
            _ => Ok(()),
        }
    }
}
fn row_values(row: &Bound<'_, PyDict>) -> PyResult<Vec<(String, Value)>> {
    row.iter()
        .map(|(key, value)| Ok((key.extract()?, Value::read(&value)?)))
        .collect()
}
fn row_object<'py>(py: Python<'py>, row: Vec<(&str, &Value)>) -> PyResult<Bound<'py, PyDict>> {
    let result = PyDict::new(py);
    for (key, value) in row {
        result.set_item(key, value.object(py)?)?;
    }
    Ok(result)
}

/// Rust-owned maps for scalar and relation field snapshots. Keys retain insertion order.
#[pyclass(module = "liuxin_alpha_rust._native")]
#[derive(Default)]
struct IdMap {
    values: IndexMap<BigInt, Value>,
}
#[pymethods]
impl IdMap {
    #[new]
    fn new() -> Self {
        Self::default()
    }
    fn __len__(&self) -> usize {
        self.values.len()
    }
    fn __contains__(&self, key: BigInt) -> bool {
        self.values.contains_key(&key)
    }
    fn __getitem__(&self, py: Python<'_>, key: BigInt) -> PyResult<Py<PyAny>> {
        self.values
            .get(&key)
            .ok_or_else(|| PyKeyError::new_err(key.to_string()))?
            .object(py)
    }
    fn __setitem__(&mut self, key: BigInt, value: &Bound<'_, PyAny>) -> PyResult<()> {
        self.values.insert(key, Value::read(value)?);
        Ok(())
    }
    fn __delitem__(&mut self, key: BigInt) -> PyResult<()> {
        self.values
            .shift_remove(&key)
            .ok_or_else(|| PyKeyError::new_err(key.to_string()))?;
        Ok(())
    }
    fn keys(&self) -> Vec<BigInt> {
        self.values.keys().cloned().collect()
    }
    fn values(&self, py: Python<'_>) -> PyResult<Vec<Py<PyAny>>> {
        self.values.values().map(|value| value.object(py)).collect()
    }
    fn items(&self, py: Python<'_>) -> PyResult<Vec<(BigInt, Py<PyAny>)>> {
        self.values
            .iter()
            .map(|(key, value)| Ok((key.clone(), value.object(py)?)))
            .collect()
    }
    fn __iter__(slf: PyRef<'_, Self>, py: Python<'_>) -> PyResult<Py<PyAny>> {
        Ok(PyList::new(py, slf.keys())?
            .call_method0("__iter__")?
            .unbind())
    }
    #[pyo3(signature = (key, default=None))]
    fn get(&self, py: Python<'_>, key: BigInt, default: Option<Py<PyAny>>) -> PyResult<Py<PyAny>> {
        match self.values.get(&key) {
            Some(value) => value.object(py),
            None => Ok(default.unwrap_or_else(|| py.None())),
        }
    }
    #[pyo3(signature = (key, default=None))]
    fn pop(
        &mut self,
        py: Python<'_>,
        key: BigInt,
        default: Option<Py<PyAny>>,
    ) -> PyResult<Py<PyAny>> {
        match self.values.shift_remove(&key) {
            Some(value) => value.object(py),
            None => Ok(default.unwrap_or_else(|| py.None())),
        }
    }
    fn clear(&mut self) {
        self.values.clear();
    }
    fn __traverse__(&self, visit: PyVisit<'_>) -> Result<(), PyTraverseError> {
        for value in self.values.values() {
            value.traverse(&visit)?;
        }
        Ok(())
    }
    fn __clear__(&mut self) {
        self.clear();
    }
}

struct Bucket {
    key: Value,
    ids: BTreeSet<BigInt>,
}
type ValueIndex = HashMap<isize, Vec<Bucket>>;
#[pyclass(module = "liuxin_alpha_rust._native")]
struct ColumnStore {
    table: Table<BigInt, Value>,
    headings: Vec<String>,
    indexes: HashMap<String, ValueIndex>,
}
impl ColumnStore {
    fn add_indexes(&mut self, py: Python<'_>, id: &BigInt) -> PyResult<()> {
        for name in &self.headings {
            let value = self.table.get(id, name).unwrap_or(&Value::Null);
            let object = value.object(py)?;
            let hash = object.bind(py).hash()?;
            let buckets = self
                .indexes
                .entry(name.clone())
                .or_default()
                .entry(hash)
                .or_default();
            let mut matched = false;
            for bucket in buckets.iter_mut() {
                if bucket.key.equals(py, value)? {
                    bucket.ids.insert(id.clone());
                    matched = true;
                    break;
                }
            }
            if !matched {
                buckets.push(Bucket {
                    key: Value::read(object.bind(py))?,
                    ids: BTreeSet::from([id.clone()]),
                });
            }
        }
        Ok(())
    }
    fn remove_indexes(&mut self, py: Python<'_>, id: &BigInt) -> PyResult<()> {
        for name in &self.headings {
            let value = self.table.get(id, name).unwrap_or(&Value::Null);
            let hash = value.object(py)?.bind(py).hash()?;
            if let Some(index) = self.indexes.get_mut(name) {
                if let Some(buckets) = index.get_mut(&hash) {
                    for bucket in buckets.iter_mut() {
                        if bucket.key.equals(py, value)? {
                            bucket.ids.remove(id);
                            break;
                        }
                    }
                    buckets.retain(|bucket| !bucket.ids.is_empty());
                    if buckets.is_empty() {
                        index.remove(&hash);
                    }
                }
            }
        }
        Ok(())
    }
}
#[pymethods]
impl ColumnStore {
    #[new]
    fn new(headings: Vec<String>) -> Self {
        Self {
            table: Table::default(),
            headings,
            indexes: HashMap::new(),
        }
    }
    fn replace(
        &mut self,
        py: Python<'_>,
        mut rows: Vec<(BigInt, Bound<'_, PyDict>)>,
    ) -> PyResult<()> {
        let mut table = Table::default();
        rows.sort_by(|a, b| a.0.cmp(&b.0));
        for (id, row) in rows {
            table.put(id, row_values(&row)?, true);
        }
        self.table = table;
        self.reindex(py)
    }
    fn reindex(&mut self, py: Python<'_>) -> PyResult<()> {
        let old_indexes = std::mem::take(&mut self.indexes);
        self.indexes = self
            .headings
            .iter()
            .map(|name| (name.clone(), HashMap::new()))
            .collect();
        for id in self.table.order.clone() {
            if let Err(error) = self.add_indexes(py, &id) {
                self.indexes = old_indexes;
                return Err(error);
            }
        }
        Ok(())
    }
    fn patch(
        &mut self,
        py: Python<'_>,
        id: BigInt,
        row: Option<&Bound<'_, PyDict>>,
    ) -> PyResult<()> {
        let values = row.map(row_values).transpose()?;
        if self.table.positions.contains_key(&id) {
            self.remove_indexes(py, &id)?;
        }
        if let Some(values) = values {
            self.table.put(id.clone(), values, false);
            self.add_indexes(py, &id)?;
        } else {
            self.table.remove(&id, false);
        }
        Ok(())
    }
    fn delete(&mut self, py: Python<'_>, ids: Vec<BigInt>) -> PyResult<()> {
        for id in ids {
            self.table.remove(&id, true);
        }
        self.reindex(py)
    }
    fn ids(&self) -> Vec<BigInt> {
        self.table.order.clone()
    }
    fn contains(&self, id: BigInt) -> bool {
        self.table.positions.contains_key(&id)
    }
    fn row<'py>(&self, py: Python<'py>, id: BigInt) -> PyResult<Bound<'py, PyDict>> {
        row_object(
            py,
            self.table
                .row(&id)
                .ok_or_else(|| PyKeyError::new_err(id.to_string()))?,
        )
    }
    fn values(&self, py: Python<'_>, column: &str) -> PyResult<Vec<Py<PyAny>>> {
        if !self.indexes.contains_key(column) {
            return Err(PyKeyError::new_err(column.to_owned()));
        }
        self.table
            .order
            .iter()
            .map(|id| {
                if !self.table.positions.contains_key(id) {
                    return Err(PyKeyError::new_err(id.to_string()));
                }
                self.table
                    .get(id, column)
                    .unwrap_or(&Value::Null)
                    .object(py)
            })
            .collect()
    }
    /// Copy selected columns without materializing rows or hashing their values.
    fn search_columns<'py>(
        &self,
        py: Python<'py>,
        columns: Vec<String>,
    ) -> PyResult<Bound<'py, PyDict>> {
        let result = PyDict::new(py);
        for column in columns {
            if result.contains(&column)? {
                continue;
            }
            let values = PyDict::new(py);
            let mut previous = None;
            for id in &self.table.order {
                if previous == Some(id) {
                    continue;
                }
                previous = Some(id);
                match self.table.get(id, &column) {
                    Some(value) if !matches!(value, Value::Null) => {
                        values.set_item(id, value.object(py)?)?;
                    }
                    _ => {}
                }
            }
            result.set_item(column, values)?;
        }
        Ok(result)
    }
    fn unique(&self, py: Python<'_>, column: &str) -> PyResult<Vec<Py<PyAny>>> {
        let index = self
            .indexes
            .get(column)
            .ok_or_else(|| PyKeyError::new_err(column.to_owned()))?;
        index
            .values()
            .flatten()
            .map(|bucket| bucket.key.object(py))
            .collect()
    }
    fn lookup(
        &self,
        py: Python<'_>,
        column: &str,
        value: &Bound<'_, PyAny>,
    ) -> PyResult<Vec<BigInt>> {
        let index = self
            .indexes
            .get(column)
            .ok_or_else(|| PyKeyError::new_err(column.to_owned()))?;
        let hash = value.hash()?;
        let candidate = Value::read(value)?;
        if let Some(buckets) = index.get(&hash) {
            for bucket in buckets {
                if bucket.key.equals(py, &candidate)? {
                    return Ok(bucket.ids.iter().cloned().collect());
                }
            }
        }
        Ok(Vec::new())
    }
    fn __traverse__(&self, visit: PyVisit<'_>) -> Result<(), PyTraverseError> {
        for values in self.table.columns.values() {
            for value in values.iter().flatten() {
                value.traverse(&visit)?;
            }
        }
        for index in self.indexes.values() {
            for bucket in index.values().flatten() {
                bucket.key.traverse(&visit)?;
            }
        }
        Ok(())
    }
    fn __clear__(&mut self) {
        self.table = Table::default();
        self.indexes.clear();
    }
}

#[pyclass(module = "liuxin_alpha_rust._native")]
struct LinkRecord {
    #[pyo3(get)]
    src_id: BigInt,
    #[pyo3(get)]
    dst_id: BigInt,
    #[pyo3(get)]
    row_id: Option<BigInt>,
    #[pyo3(get)]
    link_type: Option<String>,
    #[pyo3(get)]
    priority: Option<f64>,
    #[pyo3(get)]
    sequence: usize,
    row: Vec<(String, Value)>,
}
#[pymethods]
impl LinkRecord {
    #[new]
    #[pyo3(signature = (*, src_id, dst_id, row_dict, row_id, link_type, priority, sequence))]
    #[allow(clippy::too_many_arguments)]
    fn new(
        src_id: BigInt,
        dst_id: BigInt,
        row_dict: &Bound<'_, PyDict>,
        row_id: Option<BigInt>,
        link_type: Option<String>,
        priority: Option<f64>,
        sequence: usize,
    ) -> PyResult<Self> {
        Ok(Self {
            src_id,
            dst_id,
            row_id,
            link_type,
            priority,
            sequence,
            row: row_values(row_dict)?,
        })
    }
    #[getter]
    fn row_dict<'py>(&self, py: Python<'py>) -> PyResult<Bound<'py, PyDict>> {
        row_object(
            py,
            self.row
                .iter()
                .map(|(key, value)| (key.as_str(), value))
                .collect(),
        )
    }
    fn __traverse__(&self, visit: PyVisit<'_>) -> Result<(), PyTraverseError> {
        for (_, value) in &self.row {
            value.traverse(&visit)?;
        }
        Ok(())
    }
    fn __clear__(&mut self) {
        self.row.clear();
    }
}

#[pyclass(module = "liuxin_alpha_rust._native")]
#[derive(Default)]
struct LinkStore {
    links: Links<BigInt, Py<LinkRecord>>,
    rows: BTreeMap<BigInt, usize>,
}
#[pymethods]
impl LinkStore {
    #[new]
    fn new() -> Self {
        Self::default()
    }
    fn insert(&mut self, py: Python<'_>, record: Py<LinkRecord>) -> PyResult<()> {
        let view = record.borrow(py);
        if self.links.records.contains_key(&view.sequence) {
            return Err(PyValueError::new_err("duplicate link sequence"));
        }
        let seq = view.sequence;
        let src = view.src_id.clone();
        let dst = view.dst_id.clone();
        if let Some(id) = &view.row_id {
            self.rows.insert(id.clone(), seq);
        }
        drop(view);
        self.links.insert(seq, src, dst, record);
        Ok(())
    }
    fn remove(&mut self, py: Python<'_>, record: &LinkRecord) {
        self.links
            .remove(record.sequence, &record.src_id, &record.dst_id);
        if let Some(id) = &record.row_id {
            self.rows.remove(id);
        }
        let _ = py;
    }
    fn records(&self, py: Python<'_>) -> Vec<Py<LinkRecord>> {
        self.links
            .records
            .values()
            .map(|record| record.clone_ref(py))
            .collect()
    }
    /// Minimal physical links, with the host's last-row-wins identity semantics.
    #[pyo3(signature = (id_column, type_column))]
    fn links_back<'py>(
        &self,
        py: Python<'py>,
        id_column: Option<&str>,
        type_column: Option<&str>,
    ) -> PyResult<Bound<'py, PyDict>> {
        let links = PyDict::new(py);
        for record in self.links.records.values() {
            let record = record.borrow(py);
            let column_value = |column: &str| {
                record
                    .row
                    .iter()
                    .find(|(name, _)| name == column)
                    .map(|(_, value)| value)
                    .unwrap_or(&Value::Null)
                    .object(py)
            };
            let key = match id_column {
                Some(column) => column_value(column)?,
                None => record.sequence.into_py_any(py)?,
            };
            let kind = match type_column {
                Some(column) => column_value(column)?,
                None => py.None(),
            };
            links.set_item(key, (&record.src_id, &record.dst_id, kind))?;
        }
        let result = PyDict::new(py);
        for link in links.values().iter() {
            let destination = link.get_item(1)?;
            if let Some(among) = result.get_item(&destination)? {
                among.cast::<PyList>()?.append(link)?;
            } else {
                result.set_item(destination, PyList::new(py, [link])?)?;
            }
        }
        Ok(result)
    }
    fn get(
        &self,
        py: Python<'_>,
        kind: &str,
        key: BigInt,
        second: Option<BigInt>,
    ) -> Vec<Py<LinkRecord>> {
        let sequences = match kind {
            "src" => self.links.sources.get(&key),
            "dst" => self.links.destinations.get(&key),
            "pair" => second.and_then(|dst| self.links.pairs.get(&(key, dst))),
            _ => None,
        };
        sequences
            .into_iter()
            .flatten()
            .filter_map(|seq| self.links.records.get(seq))
            .map(|record| record.clone_ref(py))
            .collect()
    }
    fn row(&self, py: Python<'_>, id: BigInt) -> Option<Py<LinkRecord>> {
        self.rows
            .get(&id)
            .and_then(|seq| self.links.records.get(seq))
            .map(|record| record.clone_ref(py))
    }
    fn keys(&self, kind: &str) -> Vec<BigInt> {
        match kind {
            "src" => self.links.sources.keys().cloned().collect(),
            "dst" => self.links.destinations.keys().cloned().collect(),
            "row" => self.rows.keys().cloned().collect(),
            _ => vec![],
        }
    }
    fn pairs(&self) -> Vec<(BigInt, BigInt)> {
        self.links.pairs.keys().cloned().collect()
    }
    fn repeated(&self, kind: &str) -> usize {
        let index = if kind == "src" {
            &self.links.sources
        } else {
            &self.links.destinations
        };
        index.values().filter(|ids| ids.len() > 1).count()
    }
    fn clear(&mut self) {
        self.links = Links::default();
        self.rows.clear();
    }
    fn __traverse__(&self, visit: PyVisit<'_>) -> Result<(), PyTraverseError> {
        for record in self.links.records.values() {
            visit.call(record)?;
        }
        Ok(())
    }
    fn __clear__(&mut self) {
        self.clear();
    }
}

#[pymodule(gil_used = true)]
fn _native(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<ColumnStore>()?;
    m.add_class::<IdMap>()?;
    m.add_class::<LinkRecord>()?;
    m.add_class::<LinkStore>()?;
    Ok(())
}
