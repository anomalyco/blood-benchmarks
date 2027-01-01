use std::error::Error;
use std::fmt::Write as _;
use std::fs;
use std::io;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};
use std::time::{Instant, SystemTime, UNIX_EPOCH};

const RUNS: usize = 7;
const BLOOD_TEST_COUNT: usize = 13;

fn suite_dir() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR"))
        .parent()
        .expect("Rust manifest is inside the suite")
        .to_path_buf()
}

fn set_limit(path: &Path, declaration: &str, value: usize) -> Result<(), Box<dyn Error>> {
    let source = fs::read_to_string(path)?;
    let mut matches = 0;
    let mut changed = String::with_capacity(source.len());
    for line in source.split_inclusive('\n') {
        if line.trim_start().starts_with(declaration) {
            matches += 1;
            let equals = line
                .find('=')
                .ok_or_else(|| format!("missing `=` in {declaration} declaration"))?;
            let content_end = line.trim_end_matches(['\r', '\n']).len();
            let value_end = line[..content_end].rfind(';').unwrap_or(content_end);
            if value_end <= equals {
                return Err(format!("malformed {declaration} declaration").into());
            }
            changed.push_str(&line[..equals + 1]);
            changed.push_str(&format!(" {value}"));
            changed.push_str(&line[value_end..]);
        } else {
            changed.push_str(line);
        }
    }
    if matches != 1 {
        return Err(
            format!("expected one {declaration} declaration in {path:?}, found {matches}").into(),
        );
    }
    fs::write(path, changed)?;
    Ok(())
}

fn rust_limit(path: &Path, value: usize) -> Result<(), Box<dyn Error>> {
    set_limit(path, "const HEAD_WORD_LIMIT:", value)
}

fn blood_limit(path: &Path, value: usize) -> Result<(), Box<dyn Error>> {
    set_limit(path, "priv const HEAD_WORD_LIMIT:", value)
}

struct RestoreSources {
    rust_path: PathBuf,
    rust_source: String,
    blood_path: PathBuf,
    blood_source: String,
}

impl RestoreSources {
    fn new(rust_path: PathBuf, blood_path: PathBuf) -> Result<Self, Box<dyn Error>> {
        Ok(Self {
            rust_source: fs::read_to_string(&rust_path)?,
            blood_source: fs::read_to_string(&blood_path)?,
            rust_path,
            blood_path,
        })
    }
}

impl Drop for RestoreSources {
    fn drop(&mut self) {
        let _ = fs::write(&self.rust_path, &self.rust_source);
        let _ = fs::write(&self.blood_path, &self.blood_source);
    }
}

struct RemoveOnDrop(PathBuf);

impl Drop for RemoveOnDrop {
    fn drop(&mut self) {
        let _ = fs::remove_dir_all(&self.0);
    }
}

fn temporary_dir(parent: &Path, prefix: &str) -> io::Result<(PathBuf, RemoveOnDrop)> {
    let tick = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_nanos();
    let path = parent.join(format!("{prefix}{}-{tick}", std::process::id()));
    fs::create_dir(&path)?;
    Ok((path.clone(), RemoveOnDrop(path)))
}

fn run(command: &mut Command, cwd: &Path) -> Result<(f64, String), Box<dyn Error>> {
    command
        .current_dir(cwd)
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());
    let started = Instant::now();
    let output = command.output()?;
    let elapsed = started.elapsed().as_secs_f64();
    let mut text = String::from_utf8_lossy(&output.stdout).into_owned();
    text.push_str(&String::from_utf8_lossy(&output.stderr));
    if !output.status.success() {
        return Err(format!("command failed ({}): {:?}\n{text}", output.status, command).into());
    }
    Ok((elapsed, text))
}

fn rust_command(manifest: &Path, target: &Path) -> Command {
    let mut command = Command::new("cargo");
    command
        .arg("test")
        .arg("--locked")
        .arg("--manifest-path")
        .arg(manifest)
        .env("CARGO_TARGET_DIR", target);
    command
}

fn blood_command(binary: &Path, database: &Path, no_cache: bool) -> Command {
    let mut command = Command::new(binary);
    command.arg("--db").arg(database).arg("test");
    if no_cache {
        command.env("BLOOD_NO_VERDICT_CACHE", "1");
    }
    command
}

fn measure_once(command: &mut Command, cwd: &Path) -> Result<f64, Box<dyn Error>> {
    run(command, cwd).map(|(elapsed, _)| elapsed)
}

fn field_count(output: &str, field: &str) -> Option<usize> {
    output
        .split_whitespace()
        .find_map(|word| word.strip_prefix(field)?.parse().ok())
}

fn require_test_counts(
    output: &str,
    executed: usize,
    cached: Option<usize>,
) -> Result<(), Box<dyn Error>> {
    let got_executed = field_count(output, "executed=");
    let got_cached = field_count(output, "cached=");
    if got_executed != Some(executed) || cached.is_some_and(|count| got_cached != Some(count)) {
        return Err(format!(
            "unexpected Blood test counts (executed={got_executed:?}, cached={got_cached:?}):\n{output}"
        )
        .into());
    }
    Ok(())
}

fn version(program: &str, args: &[&str]) -> Result<String, Box<dyn Error>> {
    let output = Command::new(program).args(args).output()?;
    if !output.status.success() {
        return Err(format!("could not query {program} version").into());
    }
    Ok(String::from_utf8_lossy(&output.stdout).trim().to_owned())
}

fn load_average() -> Result<Vec<f64>, Box<dyn Error>> {
    let contents = fs::read_to_string("/proc/loadavg")?;
    Ok(contents
        .split_whitespace()
        .take(3)
        .map(str::parse)
        .collect::<Result<Vec<f64>, _>>()?)
}

fn median(sorted: &[f64]) -> f64 {
    if sorted.len() % 2 == 0 {
        (sorted[sorted.len() / 2 - 1] + sorted[sorted.len() / 2]) / 2.0
    } else {
        sorted[sorted.len() / 2]
    }
}

fn p90_inclusive(sorted: &[f64]) -> f64 {
    let position = (sorted.len() - 1) as f64 * 0.9;
    let lower = position.floor() as usize;
    let upper = position.ceil() as usize;
    sorted[lower] + (sorted[upper] - sorted[lower]) * (position - lower as f64)
}

fn json_number(value: f64) -> String {
    format!("{value:.9}")
}

fn json_numbers(values: &[f64]) -> String {
    format!(
        "[{}]",
        values
            .iter()
            .map(|value| json_number(*value))
            .collect::<Vec<_>>()
            .join(", ")
    )
}

fn stats_json(samples: &[f64]) -> String {
    let mut sorted = samples.to_vec();
    sorted.sort_by(f64::total_cmp);
    format!(
        "{{\"samples\": {}, \"median_seconds\": {}, \"p90_seconds\": {}, \"min_seconds\": {}, \"max_seconds\": {}}}",
        json_numbers(samples),
        json_number(median(&sorted)),
        json_number(p90_inclusive(&sorted)),
        json_number(sorted[0]),
        json_number(sorted[sorted.len() - 1]),
    )
}

fn usize_array(values: &[usize]) -> String {
    format!(
        "[{}]",
        values
            .iter()
            .map(usize::to_string)
            .collect::<Vec<_>>()
            .join(", ")
    )
}

fn main() -> Result<(), Box<dyn Error>> {
    let base = suite_dir();
    let rust_manifest = base.join("rust/Cargo.toml");
    let rust_source = base.join("rust/src/lib.rs");
    let blood_source = base.join("blood/lib.blood");
    let blood_project = base.join("blood");
    let blood_binary = std::env::var_os("BLOOD_BIN")
        .map(PathBuf::from)
        .unwrap_or_else(|| base.join("toolchain/blood"));
    if !blood_binary.is_file() {
        return Err(format!("Blood CLI missing: {blood_binary:?}").into());
    }

    let _restore = RestoreSources::new(rust_source.clone(), blood_source.clone())?;
    rust_limit(&rust_source, 2)?;
    blood_limit(&blood_source, 2)?;

    let mut measurements = String::new();
    let rust_version = version("rustc", &["--version"])?;
    let cargo_version = version("cargo", &["--version"])?;
    let blood_version = version(
        blood_binary.to_str().ok_or("Blood path is not UTF-8")?,
        &["--version"],
    )?;
    let load_start = load_average()?;
    let (cold_dir, _cold_cleanup) = temporary_dir(&base, ".benchmark-cold-")?;
    let mut cold_rust_command = rust_command(&rust_manifest, &cold_dir.join("cargo-target"));
    let mut cold_blood_command = blood_command(&blood_binary, &cold_dir.join("blood-db"), false);
    let cold_rust = measure_once(
        &mut cold_rust_command,
        base.parent().ok_or("suite has no parent")?,
    )?;
    let (elapsed, output) = run(&mut cold_blood_command, &blood_project)?;
    let cold_blood = elapsed;
    require_test_counts(&output, BLOOD_TEST_COUNT, None)?;
    let cold_blood_executed = field_count(&output, "executed=").unwrap_or(0);
    let cold_blood_cached = field_count(&output, "cached=").unwrap_or(0);

    let warm_dir = base.join(".benchmark-cache");
    fs::create_dir(&warm_dir).map_err(|error| {
        if error.kind() == io::ErrorKind::AlreadyExists {
            format!("refusing to overwrite existing cache: {warm_dir:?}")
        } else {
            error.to_string()
        }
    })?;
    let _warm_cleanup = RemoveOnDrop(warm_dir.clone());
    let mut rust_warmup_command = rust_command(&rust_manifest, &warm_dir.join("cargo-target"));
    let mut blood_warmup_command = blood_command(&blood_binary, &warm_dir.join("blood-db"), false);
    let rust_warmup = measure_once(
        &mut rust_warmup_command,
        base.parent().ok_or("suite has no parent")?,
    )?;
    let (blood_warmup, output) = run(&mut blood_warmup_command, &blood_project)?;
    require_test_counts(&output, BLOOD_TEST_COUNT, None)?;
    let warm_executed = field_count(&output, "executed=").unwrap_or(0);
    let warm_cached = field_count(&output, "cached=").unwrap_or(0);

    let mut rust_no_op = Vec::new();
    let mut blood_no_op = Vec::new();
    let mut blood_uncached_no_op = Vec::new();
    let mut blood_cached_counts = Vec::new();
    let mut blood_uncached_counts = Vec::new();
    let mut rust_no_op_command = rust_command(&rust_manifest, &warm_dir.join("cargo-target"));
    let mut blood_no_op_command = blood_command(&blood_binary, &warm_dir.join("blood-db"), false);
    let mut blood_uncached_command = blood_command(&blood_binary, &warm_dir.join("blood-db"), true);
    for index in 0..RUNS {
        let order = if index % 2 == 0 {
            ["rust", "blood", "blood_uncached"]
        } else {
            ["blood_uncached", "blood", "rust"]
        };
        for name in order {
            match name {
                "rust" => rust_no_op.push(measure_once(
                    &mut rust_no_op_command,
                    base.parent().ok_or("suite has no parent")?,
                )?),
                "blood" => {
                    let (elapsed, output) = run(&mut blood_no_op_command, &blood_project)?;
                    require_test_counts(&output, 0, Some(BLOOD_TEST_COUNT))?;
                    blood_no_op.push(elapsed);
                    blood_cached_counts.push((
                        field_count(&output, "executed=").unwrap_or(0),
                        field_count(&output, "cached=").unwrap_or(0),
                    ));
                }
                "blood_uncached" => {
                    let (elapsed, output) = run(&mut blood_uncached_command, &blood_project)?;
                    require_test_counts(&output, BLOOD_TEST_COUNT, None)?;
                    blood_uncached_no_op.push(elapsed);
                    blood_uncached_counts.push(field_count(&output, "executed=").unwrap_or(0));
                }
                _ => unreachable!(),
            }
        }
    }

    let load_before_edit = load_average()?;
    let mut rust_edited = Vec::new();
    let mut blood_edited = Vec::new();
    let mut blood_edit_executed = Vec::new();
    let mut blood_edit_cached = Vec::new();
    let mut rust_edit_command = rust_command(&rust_manifest, &warm_dir.join("cargo-target"));
    let mut blood_edit_command = blood_command(&blood_binary, &warm_dir.join("blood-db"), false);
    for index in 0..RUNS {
        let target = index + 3;
        let order = if index % 2 == 0 {
            ["rust", "blood"]
        } else {
            ["blood", "rust"]
        };
        for name in order {
            let started = Instant::now();
            let output = if name == "rust" {
                rust_limit(&rust_source, target)?;
                run(
                    &mut rust_edit_command,
                    base.parent().ok_or("suite has no parent")?,
                )?
                .1
            } else {
                blood_limit(&blood_source, target)?;
                let output = run(&mut blood_edit_command, &blood_project)?.1;
                let executed = field_count(&output, "executed=").unwrap_or(0);
                if executed < 1 {
                    return Err(format!("edited Blood source executed no tests:\n{output}").into());
                }
                blood_edit_executed.push(executed);
                blood_edit_cached.push(field_count(&output, "cached=").unwrap_or(0));
                output
            };
            let _ = output;
            let elapsed = started.elapsed().as_secs_f64();
            if name == "rust" {
                rust_edited.push(elapsed);
            } else {
                blood_edited.push(elapsed);
            }
        }
    }
    let load_after_edit = load_average()?;

    writeln!(
        &mut measurements,
        "{{\n  \"machine\": \"Debian x86_64, AMD Ryzen 5 PRO 2400G\",\n  \"rust\": {:?},\n  \"cargo\": {:?},\n  \"blood\": {:?},\n  \"load_average_at_start\": {},\n  \"runs_per_warm_phase\": {},\n  \"policy_edit\": \"set HEAD_WORD_LIMIT to a new value from 3 through 9; write source then run tests\",",
        rust_version,
        cargo_version,
        blood_version,
        json_numbers(&load_start),
        RUNS
    )?;
    writeln!(
        &mut measurements,
        "  \"phases\": {{\n    \"cold_rust_seconds\": {},\n    \"cold_blood_seconds\": {},\n    \"cold_blood_tests\": {{\"executed\": {}, \"cached\": {}}},\n    \"warmup_seconds\": {{\"rust\": {}, \"blood\": {}}},\n    \"blood_warmup_tests\": {{\"executed\": {}, \"cached\": {}}},\n    \"warm_no_op\": {{\"rust\": {}, \"blood\": {}}},\n    \"blood_cached_no_op_tests\": [{}],\n    \"warm_blood_uncached_no_op\": {},\n    \"warm_edit_and_test\": {{\"rust\": {}, \"blood\": {}}},\n    \"blood_edited_tests_executed\": {},\n    \"blood_edited_tests_cached\": {}\n  }},",
        json_number(cold_rust),
        json_number(cold_blood),
        cold_blood_executed,
        cold_blood_cached,
        json_number(rust_warmup),
        json_number(blood_warmup),
        warm_executed,
        warm_cached,
        stats_json(&rust_no_op),
        stats_json(&blood_no_op),
        blood_cached_counts
            .iter()
            .map(|(executed, cached)| format!("{{\"executed\": {executed}, \"cached\": {cached}}}"))
            .collect::<Vec<_>>()
            .join(", "),
        format!(
            "{{\"samples\": {}, \"median_seconds\": {}, \"p90_seconds\": {}, \"min_seconds\": {}, \"max_seconds\": {}, \"executed_tests_per_run\": {}}}",
            json_numbers(&blood_uncached_no_op),
            json_number({
                let mut values = blood_uncached_no_op.clone();
                values.sort_by(f64::total_cmp);
                median(&values)
            }),
            json_number({
                let mut values = blood_uncached_no_op.clone();
                values.sort_by(f64::total_cmp);
                p90_inclusive(&values)
            }),
            json_number(
                blood_uncached_no_op
                    .iter()
                    .copied()
                    .fold(f64::INFINITY, f64::min)
            ),
            json_number(
                blood_uncached_no_op
                    .iter()
                    .copied()
                    .fold(f64::NEG_INFINITY, f64::max)
            ),
            usize_array(&blood_uncached_counts)
        ),
        stats_json(&rust_edited),
        stats_json(&blood_edited),
        usize_array(&blood_edit_executed),
        usize_array(&blood_edit_cached)
    )?;
    writeln!(
        &mut measurements,
        "  \"load_average_before_edit_samples\": {},\n  \"load_average_after_edit_samples\": {}\n}}",
        json_numbers(&load_before_edit),
        json_numbers(&load_after_edit)
    )?;

    let result_path = base.join("pilot-results.json");
    fs::write(&result_path, &measurements)?;
    print!("{measurements}");
    Ok(())
}
