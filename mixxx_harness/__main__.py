import logging
import sys

from mixxx_harness import host


def main(argv: list[str]) -> int:
    if len(argv) != 1 or argv[0] not in ("launch", "plan", "dashboard"):
        print(host.__doc__, file=sys.stderr)
        return 2
    cfg = host.load_config()
    cfg.state_dir.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                        handlers=[logging.StreamHandler(), logging.FileHandler(cfg.state_dir / "host.log")])
    if argv[0] == "dashboard":
        from mixxx_harness import dashboard  # PySide6 only when asked for
        return dashboard.main(cfg)
    return host.launch(cfg) if argv[0] == "launch" else host.plan(cfg)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
