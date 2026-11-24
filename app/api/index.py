"""Vercel entry point: Vercel's Python runtime serves the WSGI object named `app`."""
import os, sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from app import create_app

app = create_app()
