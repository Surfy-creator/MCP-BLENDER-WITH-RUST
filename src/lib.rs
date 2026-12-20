//! bmcp: a secure, token-lean bridge between MCP clients and Blender.

pub mod bridge;
pub mod compat;
pub mod headless;
pub mod install;
pub mod mcp;
pub mod proto;
pub mod session;
pub mod tools;

/// `println!` that never panics: a closed stdout (`bmcp install | head`) is not an error.
#[macro_export]
macro_rules! say {
    ($($arg:tt)*) => {{
        use std::io::Write as _;
        let _ = writeln!(std::io::stdout(), $($arg)*);
    }};
}
