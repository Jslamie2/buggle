"""Run the singleton background poller process without serving HTTP."""

import os
from threading import Event


def main():
    os.environ["BUGLE_PROCESS_ROLE"] = "worker"

    # Importing the Flask app initializes SQLAlchemy and starts the worker
    # threads because BUGLE_PROCESS_ROLE is set before the import.
    from app import app  # noqa: F401

    Event().wait()


if __name__ == "__main__":
    main()
