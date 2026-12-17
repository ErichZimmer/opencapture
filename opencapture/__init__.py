"""
===========
OpenCapture
===========

Synchronized multi-camera PIV experiment planning, finite acquisition,
dataset recording, calibration, and local browser workspace.

Public API
==========
__version__ - Installed OpenCapture package version string.
"""

from pathlib import Path


__all__ = ['__version__']

__version__ = (
    Path(__file__).with_name('VERSION').read_text(encoding='utf-8').strip()
)
