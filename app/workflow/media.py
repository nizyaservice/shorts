from sqlalchemy import select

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


def invalidate_scene_assets(session, project_id: str, scene_id: str, kinds: list[str]):
    assets = session.scalars(
        select(Asset).where(
            Asset.project_id == project_id,
            Asset.scene_id == scene_id,
            Asset.kind.in_(kinds),
        )
    ).all()
    sources = []
    for asset in assets:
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
