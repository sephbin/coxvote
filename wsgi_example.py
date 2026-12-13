# Paste this into your PythonAnywhere WSGI file (Web tab > "WSGI configuration file").
# Change USERNAME to your PythonAnywhere username and pick your own PIN.
import os
import sys

path = "/home/USERNAME/coxvote"
if path not in sys.path:
    sys.path.insert(0, path)

os.environ["ADMIN_PIN"] = "change-me"   # organisers and helpers type this on /admin

from app import app as application  # noqa: E402
