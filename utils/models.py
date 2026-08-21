import os
from pathlib import Path
import orientation_core as oc
from lib.model_db import list_db_models


def _resolve_model_paths(settings, document_type, model_override=None):
    """
    Resolve which orientation-model checkpoint(s) to use.
    Supports explicit model_override (e.g. from UI selector), matching profile from DB,
    and automatic filesystem fallback to Model/*.pth checkpoints.
    """
    if model_override:
        if isinstance(model_override, list) and model_override:
            return model_override, "override"
        if isinstance(model_override, str) and model_override.strip():
            p = Path(model_override.strip())
            if p.exists():
                return [str(p.resolve())], p.name
            # If path doesn't exist directly, check relative to Model/
            m_path = Path(__file__).parent.parent / "Model" / model_override.strip()
            if m_path.exists():
                return [str(m_path.resolve())], m_path.name

    profiles = list_db_models()
    profile = oc.pick_profile(profiles, document_type)
    if profile and profile.get('model_paths'):
        valid_paths = [p for p in profile['model_paths'] if Path(p).exists()]
        if valid_paths:
            return valid_paths, profile.get('name', 'Profile Match')

    # Fallback: scan local Model/ directory for any .pth checkpoints
    model_dir = Path(__file__).parent.parent / "Model"
    discovered = []
    if model_dir.exists() and model_dir.is_dir():
        for p in sorted(model_dir.iterdir()):
            if p.is_file() and p.suffix.lower() in ('.pth', '.pt'):
                discovered.append(str(p.resolve()))

    if discovered:
        return discovered, f"Auto-discovered ({Path(discovered[0]).name})"

    return None, (profile or {}).get('name', 'None')