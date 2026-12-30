//! Whole-word, case-insensitive search for many phrases in one pass over a text.
//!
//! For every phrase `p` this answers exactly what Python's
//! `re.search(r"(?<![a-z0-9+#])" + re.escape(p) + r"(?![a-z0-9+#])", text, re.I)` answers, for ASCII phrases.
//! `internpilot/knowledge/phrases.py` holds the equivalent Python implementation and chooses between the two.
#![forbid(unsafe_code)]

use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;

/// Any character that no ASCII phrase can contain and that is not a word character.
const OTHER: u8 = 0xFF;

/// Lowercase as `re.I` compares: besides A-Z, four non-ASCII letters match an ASCII one.
fn fold(c: char) -> u8 {
    match c {
        '\u{130}' | '\u{131}' => b'i',
        '\u{17F}' => b's',
        '\u{212A}' => b'k',
        c if c.is_ascii() => (c as u8).to_ascii_lowercase(),
        _ => OTHER,
    }
}

fn is_word(b: u8) -> bool {
    b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'+' || b == b'#'
}

/// A trie over the phrases, stored as one flat table: `next[node * width + class]`, where 0 means "no child".
#[pyclass(frozen)]
struct PhraseScanner {
    class: [u8; 256],
    width: usize,
    next: Vec<u32>,
    /// Phrase number + 1 for a node that ends a phrase, else 0.
    ends: Vec<u32>,
    phrases: usize,
}

#[pymethods]
impl PhraseScanner {
    #[new]
    fn new(phrases: Vec<String>) -> PyResult<Self> {
        if phrases.iter().any(|p| p.is_empty() || !p.is_ascii()) {
            return Err(PyValueError::new_err("phrases must be non-empty ASCII"));
        }
        let mut class = [0u8; 256];
        let mut width = 1usize; // class 0: a character no phrase uses
        for b in phrases.iter().flat_map(|p| p.bytes()) {
            let slot = &mut class[b.to_ascii_lowercase() as usize];
            if *slot == 0 {
                *slot = width as u8; // at most 128 distinct ASCII characters
                width += 1;
            }
        }
        let mut next = vec![0u32; width];
        let mut ends = vec![0u32];
        for (number, phrase) in phrases.iter().enumerate() {
            let mut node = 0usize;
            for b in phrase.bytes() {
                let edge = node * width + class[b.to_ascii_lowercase() as usize] as usize;
                if next[edge] == 0 {
                    next[edge] = ends.len() as u32;
                    ends.push(0);
                    next.resize(next.len() + width, 0);
                }
                node = next[edge] as usize;
            }
            ends[node] = number as u32 + 1;
        }
        Ok(Self {
            class,
            width,
            next,
            ends,
            phrases: phrases.len(),
        })
    }

    /// Numbers (positions in the constructor's list) of the phrases found in `text`, ascending.
    fn find(&self, text: &str) -> Vec<usize> {
        let text: Vec<u8> = text.chars().map(fold).collect();
        let mut hit = vec![false; self.phrases];
        for start in 0..text.len() {
            if start > 0 && is_word(text[start - 1]) {
                continue;
            }
            let mut node = 0usize;
            for (i, &b) in text.iter().enumerate().skip(start) {
                let class = self.class[b as usize] as usize;
                if class == 0 {
                    break;
                }
                node = self.next[node * self.width + class] as usize;
                if node == 0 {
                    break;
                }
                if self.ends[node] != 0 && text.get(i + 1).is_none_or(|&b| !is_word(b)) {
                    hit[self.ends[node] as usize - 1] = true;
                }
            }
        }
        hit.iter()
            .enumerate()
            .filter_map(|(i, &h)| h.then_some(i))
            .collect()
    }
}

#[pymodule]
fn internpilot_native(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add_class::<PhraseScanner>()
}
