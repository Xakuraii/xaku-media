use std::fs::File;
use std::io::{BufReader, Read};
use std::path::Path;

use rayon::prelude::*;

use super::{bounded_rayon_pool, HashFileResult};

const HASH_BUF_SIZE: usize = 128 * 1024;

/// Streaming BLAKE3 hashing without loading whole files into memory.
pub fn stream_blake3_file(path: &Path) -> Result<String, String> {
    let file = File::open(path).map_err(|e| format!("Failed to open '{}': {e}", path.display()))?;
    let mut reader = BufReader::with_capacity(HASH_BUF_SIZE, file);
    let mut hasher = blake3::Hasher::new();
    let mut buf = vec![0u8; HASH_BUF_SIZE];
    loop {
        let n = reader
            .read(&mut buf)
            .map_err(|e| format!("Failed reading '{}': {e}", path.display()))?;
        if n == 0 {
            break;
        }
        hasher.update(&buf[..n]);
    }
    Ok(hasher.finalize().to_hex().to_string())
}

pub fn hash_files_batch(items: Vec<(String, String)>) -> Result<Vec<HashFileResult>, String> {
    let pool = bounded_rayon_pool()?;
    let out = pool.install(|| {
        items
            .into_par_iter()
            .map(|(asset_id, abs_path)| match stream_blake3_file(Path::new(&abs_path)) {
                Ok(hex) => HashFileResult {
                    asset_id,
                    ok: true,
                    exact_blake3: hex,
                    error: None,
                },
                Err(err) => HashFileResult {
                    asset_id,
                    ok: false,
                    exact_blake3: String::new(),
                    error: Some(err),
                },
            })
            .collect()
    });
    Ok(out)
}
