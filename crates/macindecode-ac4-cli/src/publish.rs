//! 将同目录临时文件原子发布到尚未占用的目标名。

use std::{fs, io, path::Path};

pub(crate) fn by_hard_link(temp: &Path, output: &Path) -> io::Result<()> {
    fs::hard_link(temp, output)?;
    // 目标已经提交。清理临时链接失败不影响已发布的文件。
    let _ = fs::remove_file(temp);
    Ok(())
}

pub(crate) fn on_rename_error(temp: &Path, output: &Path, error: io::Error) -> io::Result<()> {
    if error.kind() == io::ErrorKind::Unsupported {
        by_hard_link(temp, output)
    } else {
        Err(error)
    }
}

#[cfg(test)]
#[path = "../tests/common/temp_dir.rs"]
mod temp_dir;

#[cfg(test)]
mod tests {
    use super::*;
    use temp_dir::TempDir;

    #[test]
    fn unsupported_rename_falls_back_without_clobbering() {
        let dir = TempDir::new();
        let temp = dir.path().join("pending");
        let output = dir.path().join("output");
        fs::write(&temp, b"first").unwrap();
        let fallback = || on_rename_error(&temp, &output, io::ErrorKind::Unsupported.into());
        fallback().unwrap();
        assert!(!temp.exists());
        fs::write(&temp, b"second").unwrap();
        assert_eq!(fallback().unwrap_err().kind(), io::ErrorKind::AlreadyExists);
        assert_eq!(fs::read(&output).unwrap(), b"first");
        assert_eq!(fs::read(&temp).unwrap(), b"second");
        fs::remove_file(&output).unwrap();
        let error = on_rename_error(&temp, &output, io::ErrorKind::PermissionDenied.into());
        assert_eq!(error.unwrap_err().kind(), io::ErrorKind::PermissionDenied);
        assert!(!output.exists());
    }
}
