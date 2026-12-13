//! WHISP-283: Rust `whisper_core` standalone native CLI binary (`whisper-core`).

use std::env;
use std::fs;
use std::process;

fn eval_simple_wh(source: &str) -> Result<i64, String> {
    for line in source.lines() {
        let trimmed = line.trim();
        if let Some(rest) = trimmed.strip_prefix("return ") {
            let expr = rest.trim().trim_end_matches(';');
            if let Ok(v) = expr.parse::<i64>() {
                return Ok(v);
            }
            if let Some((a, b)) = expr.split_once('+') {
                let lhs = a.trim().parse::<i64>().map_err(|e| e.to_string())?;
                let rhs = b.trim().parse::<i64>().map_err(|e| e.to_string())?;
                return Ok(lhs + rhs);
            }
        }
    }
    Ok(0)
}

fn main() {
    let args: Vec<String> = env::args().collect();
    if args.len() < 2 {
        eprintln!("Usage: whisper_core_cli [--version | run <file.wh>]");
        process::exit(2);
    }
    match args[1].as_str() {
        "--version" => println!("whisper-core 0.2.0"),
        "run" => {
            if args.len() < 3 {
                eprintln!("Missing .wh file path");
                process::exit(2);
            }
            let src = fs::read_to_string(&args[2]).unwrap_or_else(|e| {
                eprintln!("Failed to read {}: {e}", args[2]);
                process::exit(1);
            });
            match eval_simple_wh(&src) {
                Ok(code) => println!("{code}"),
                Err(e) => {
                    eprintln!("Error: {e}");
                    process::exit(1);
                }
            }
        }
        other => {
            eprintln!("Unknown command: {other}");
            process::exit(2);
        }
    }
}
