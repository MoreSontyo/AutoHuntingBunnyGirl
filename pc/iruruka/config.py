import json
import os


def load_config(path):
    with open(path, encoding="utf-8") as f:
        cfg = json.load(f)
    cfg["_path"] = os.path.abspath(path)
    cfg["_base"] = os.path.dirname(os.path.abspath(path))
    return cfg


def save_config(cfg):
    out = {k: v for k, v in cfg.items() if k not in ("_path", "_base")}
    with open(cfg["_path"], "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)


def resolve(cfg, p):
    return p if os.path.isabs(p) else os.path.join(cfg["_base"], p)
