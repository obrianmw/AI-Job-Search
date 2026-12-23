import os
import sys

# `serve --data NAME` must choose the data folder before Django loads its settings.
if "--data" in sys.argv:
    os.environ["JOB_AGENTS_DATA"] = sys.argv[sys.argv.index("--data") + 1]
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "config.settings")

if __name__ == "__main__":
    from django.core.management import execute_from_command_line
    execute_from_command_line(sys.argv)
