"""
run_server.py — Start the chat server.   Usage:   python run_server.py
Owner: Salma

Options:
  --port 8080        TCP port to listen on
  --db chat.db       SQLite database file (use another name for a fresh start)
"""
import argparse
import logging

from aiohttp import web

from server.app import create_app
from server.config import Config
from server.netinfo import print_banner


def main():
    parser = argparse.ArgumentParser(description="Real-time chat server (CSEN 503)")
    parser.add_argument("--host", default="0.0.0.0", help="interface to listen on (default: all)")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--db", default="chat.db", help="SQLite database file")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)-5s %(message)s",
                        datefmt="%H:%M:%S")
    logging.getLogger("aiohttp.access").setLevel(logging.WARNING)   # hide per-request spam

    config = Config(host=args.host, port=args.port, db_path=args.db)
    print_banner(args.port)
    web.run_app(create_app(config), host=args.host, port=args.port, print=None)


if __name__ == "__main__":
    main()
