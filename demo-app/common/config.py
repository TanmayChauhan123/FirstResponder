import yaml


def load_yaml(path: str, defaults: dict) -> dict:
    """Load a YAML config file, falling back to defaults if it is missing."""
    cfg = dict(defaults)
    try:
        with open(path) as f:
            cfg.update(yaml.safe_load(f) or {})
    except FileNotFoundError:
        pass
    return cfg