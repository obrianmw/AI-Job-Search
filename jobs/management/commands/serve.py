import logging
import socket

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError


class Command(BaseCommand):
    help = "Runs the dashboard and its agents on this computer only. Normally started from the control window (server.cmd)."

    def add_arguments(self, parser):
        parser.add_argument("--port", type=int, default=8765)
        parser.add_argument("--data", help="Data folder name (default: data)")
        parser.add_argument("--background", action="store_true", help="Started by the control program; the root password comes on the input")
        parser.add_argument("--unattended", action="store_true", help="No root password; only for test copies with their own --data folder")

    def handle(self, **options):
        from waitress import create_server
        from config.wsgi import application
        from jobs.models import Source
        from jobs.services import control, worker
        from jobs.services.sources import STARTERS

        if options["unattended"] and settings.DATA_DIR == settings.BASE_DIR / "data":
            raise CommandError("--unattended is only for test copies: give another folder with --data.")
        # Taking the port first, for this process alone, stops a second copy from running the same queue.
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            sock.bind(("127.0.0.1", options["port"]))
        except OSError:
            raise CommandError(f"Port {options['port']} is already in use. The server may be running already.")
        if not options["unattended"]:
            problem = control.start_check()
            if problem:
                raise CommandError(problem)
        call_command("migrate", verbosity=0)
        if not Source.objects.exists():
            Source.objects.bulk_create(Source(name=n, url=u) for n, u in STARTERS)
        control.server.check_previous_run()
        control.server.start_marker()
        server = create_server(application, sockets=[sock], threads=6)
        worker.start()
        logging.getLogger("server").info("AI Job Search is running at http://127.0.0.1:%s", options["port"])
        server.run()
