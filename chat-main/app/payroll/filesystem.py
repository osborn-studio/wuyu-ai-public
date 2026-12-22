"""Filesystem operations for payroll workspaces on Windows and Linux."""
import os
import shutil


def remove_directory(path, *, ignore_errors=False):
    path = os.path.abspath(path)
    if os.name == 'nt' and not path.startswith('\\\\?\\'):
        # Calc's extension registry can exceed MAX_PATH even in a short workspace.
        path = '\\\\?\\UNC\\' + path[2:] if path.startswith('\\\\') else '\\\\?\\' + path
    shutil.rmtree(path, ignore_errors=ignore_errors)
