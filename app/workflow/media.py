from sqlalchemy import or_, select

from app.models.db import Asset, AssetDependency, AssetVersion


def approved_asset_version(session, asset: Asset) -> AssetVersion | None:
    if asset.approved_version is None:
        return None
    return session.scalar(
        select(AssetVersion).where(
            AssetVersion.asset_id == asset.id,
            AssetVersion.version == asset.approved_version,
            AssetVersion.epoch == asset.epoch,
            AssetVersion.invalidated.is_(False),
        )
    )


def invalidate_dependents(session, project_id: str, upstream_ids: list[str]):
    visited = set()
    while upstream_ids:
        source = upstream_ids.pop()
        if source in visited:
            continue
        visited.add(source)
        rows = session.execute(
            select(Asset, AssetVersion)
            .join(AssetVersion, AssetVersion.asset_id == Asset.id)
            .join(
                AssetDependency,
                AssetDependency.downstream_version_id == AssetVersion.id,
            )
            .where(
                AssetDependency.upstream_version_id == source,
                Asset.project_id == project_id,
                AssetVersion.epoch == Asset.epoch,
                AssetVersion.invalidated.is_(False),
            )
        ).all()
        for asset, version in rows:
            version.invalidated = True
            if asset.approved_version == version.version:
                asset.approved_version = None
            upstream_ids.append(version.id)


def invalidate_scene_assets(
    session,
    project_id: str,
    scene_id: str,
    kinds: list[str],
    dialogue_slots: set[int] | None = None,
):
    assets = session.scalars(
        select(Asset).where(
            Asset.project_id == project_id,
            or_(Asset.scene_id == scene_id, Asset.kind.in_(["animatic", "render"])),
            or_(
                Asset.kind.in_(kinds),
                Asset.kind.startswith("audio:") if "audio" in kinds else False,
                Asset.kind == "keyframe_end" if "keyframe" in kinds else False,
            ),
        )
    ).all()
    sources = []
    for asset in assets:
        if (
            asset.kind.startswith("audio:")
            and dialogue_slots is not None
            and int(asset.kind.split(":")[1]) not in dialogue_slots
        ):
            continue
        sources.extend(
            session.scalars(
                select(AssetVersion.id).where(
                    AssetVersion.asset_id == asset.id, AssetVersion.epoch == asset.epoch
                )
            ).all()
        )
        asset.epoch += 1
        asset.approved_version = None
    invalidate_dependents(session, project_id, sources)


def keyframes_ready(session, project_id: str, scene_ids: set[str]) -> bool:
    assets = session.scalars(
        select(Asset).where(Asset.project_id == project_id, Asset.kind == "keyframe")
    ).all()
    approved = {
        asset.scene_id
        for asset in assets
        if approved_asset_version(session, asset) is not None
    }
    return bool(scene_ids) and scene_ids <= approved


def scene_assets(session, project_id):
    assets = session.scalars(select(Asset).where(Asset.project_id == project_id)).all()
    return {(asset.scene_id, asset.kind): asset for asset in assets}


def selected_version(session, assets, scene_id, kind):
    asset = assets.get((scene_id, kind))
    return approved_asset_version(session, asset) if asset else None


def production_stage(session, project, board):
    from app.workflow.engine import Stage

    assets = scene_assets(session, project.id)
    if not all(
        selected_version(session, assets, scene.scene_id, "keyframe")
        for scene in board.scenes
    ):
        return (
            Stage.KEYFRAMES_REVIEW
            if any(kind.startswith("keyframe") for _, kind in assets)
            else Stage.SCRIPT_APPROVED
        )
    audio_slots = [
        (scene.scene_id, f"audio:{index}")
        for scene in board.scenes
        for index in range(1, len(scene.dialogues) + 1)
    ]
    if not all(selected_version(session, assets, *slot) for slot in audio_slots):
        return (
            Stage.AUDIO_REVIEW
            if any(kind.startswith("audio:") for _, kind in assets)
            else Stage.KEYFRAMES_APPROVED
        )
    animatic = selected_version(session, assets, board.scenes[0].scene_id, "animatic")
    if not animatic:
        if (board.scenes[0].scene_id, "animatic") in assets:
            return Stage.ANIMATIC_REVIEW
        return Stage.AUDIO_REVIEW if audio_slots else Stage.KEYFRAMES_APPROVED
    if all(
        selected_version(session, assets, scene.scene_id, "video")
        for scene in board.scenes
    ):
        render = assets.get((board.scenes[0].scene_id, "render"))
        if render and approved_asset_version(session, render):
            return Stage.FINAL_APPROVED
        if render and session.scalar(
            select(AssetVersion.id)
            .where(
                AssetVersion.asset_id == render.id,
                AssetVersion.epoch == render.epoch,
                AssetVersion.invalidated.is_(False),
            )
            .limit(1)
        ):
            return Stage.RENDER_REVIEW
        return Stage.VIDEO_APPROVED
    return (
        Stage.VIDEO_REVIEW
        if any(kind == "video" for _, kind in assets)
        else Stage.ANIMATIC_APPROVED
    )
