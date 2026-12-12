import logging
import sys

from cratekeeper import host


def main(argv: list[str]) -> int:
    if len(argv) == 2 and argv[0] in ("add", "remove"):
        from cratekeeper import update
        env = update.env_dir()
        if not env:
            sys.exit("not running from the menu's cratekeeper-env (or $CRATEKEEPER_ENV): nothing to install into")
        try:
            print(getattr(update, argv[0])(host.load_config(), env, argv[1]), file=sys.stderr)
        except (ValueError, RuntimeError, OSError) as e:  # Busy, uv refused, no network / no releases
            sys.exit(str(e))
        return 0
    if len(argv) != 1 or argv[0] not in ("launch", "plan", "dashboard"):
        print(host.__doc__, file=sys.stderr)
        return 2
    cfg = host.load_config()
    cfg.state_dir.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                        handlers=[logging.StreamHandler(), logging.FileHandler(cfg.state_dir / "host.log")])
    if argv[0] == "dashboard":
        from cratekeeper import dashboard  # PySide6 only when asked for
        return dashboard.main(cfg)
    return host.launch(cfg) if argv[0] == "launch" else host.plan(cfg)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
