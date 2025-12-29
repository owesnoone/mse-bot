import shutil
import pathlib
import os
import psutil

def rotate_logs(log_dirs, keep_n=10):
    for log_dir in log_dirs:
        dir_path = pathlib.Path(log_dir)
        if dir_path.exists():
            subdirs = sorted([d for d in dir_path.iterdir() if d.is_dir()], key=lambda x: x.stat().st_mtime, reverse=True)
            for old_dir in subdirs[keep_n:]:
                shutil.rmtree(old_dir)
                # Emit event

def check_disk_space(path, threshold_gb=1):
    stat = psutil.disk_usage(path)
    free_gb = stat.free / (1024**3)
    if free_gb < threshold_gb:
        # Emit event, pause system
        return False
    return True