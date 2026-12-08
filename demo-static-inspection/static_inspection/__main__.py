from __future__ import annotations

import argparse
import logging
import os

from .app import InspectionApp


def main() -> int:
    parser = argparse.ArgumentParser(description="Static inspection camera")
    parser.add_argument("--config", default="config/inspection.json")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO,
                        format="[%(asctime)s] [%(levelname)s] %(message)s")
    app = InspectionApp(args.config)
    app._config_path = os.path.abspath(args.config)
    try:
        app.run()
    except KeyboardInterrupt:
        pass
    finally:
        app.stop_event.set()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
