#!/usr/bin/env python3
"""The capture's ffmpeg unless a test brings its own: says nothing, writes
nothing, fails. A capture that outlives its test must not touch any file."""
import sys

sys.exit(1)
