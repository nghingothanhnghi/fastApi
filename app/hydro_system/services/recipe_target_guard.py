# app/hydro_system/services/recipe_target_guard.py
# Growth recipes are shared library data that only a System Administrator may change.
# Removing hardware must therefore never remove a recipe as a side effect for anyone else.
from typing import Iterable

from fastapi import HTTPException
from sqlalchemy.orm import Session

from app.hydro_system.models.growth_recipe import GrowthRecipe


def release_recipe_targets(db: Session, actuator_ids: Iterable[int], can_edit_library: bool) -> None:
    """
    Call before deleting actuators, in the same transaction.
    Refuses (409) if library recipes target them, unless the caller may edit the library,
    in which case those recipes are removed with the hardware.
    """
    recipes = db.query(GrowthRecipe).filter(GrowthRecipe.actuator_id.in_(list(actuator_ids)))
    ids = sorted(r.id for r in recipes.all())
    if not ids:
        return
    if not can_edit_library:
        raise HTTPException(
            status_code=409,
            detail=("Cannot delete: shared library recipes target this equipment "
                    f"(recipe ID {', '.join(map(str, ids))}). "
                    "Ask a System Administrator to retarget or remove them first."),
        )
    recipes.delete(synchronize_session=False)
