"""A member's saved views and pinned objects."""



from app.kernel.commons.errors import (
    NotFoundError,
)
from app.kernel.commons.time import utc_now
from app.kernel.contracts.context import RequestContext
from app.modules.identity.application.schemas import (
    PinCreate,
    SavedViewCreate,
    SavedViewUpdate,
)
from app.modules.identity.application.service_base import IdentityServiceBase
from app.modules.identity.domain.models import (
    PinnedObject,
    SavedView,
)


class IdentityPreferences(IdentityServiceBase):
    async def list_saved_views(self, ctx: RequestContext, surface: str | None = None) -> list[SavedView]:
        """List the caller's kept filters, optionally for one screen."""
        return await self.saved_view_repo_factory(ctx).list(surface)

    async def create_saved_view(self, ctx: RequestContext, data: SavedViewCreate) -> SavedView:
        """Keep a filter under a name, replacing one of the same name."""
        repo = self.saved_view_repo_factory(ctx)
        existing = await repo.get_by_name(data.surface, data.name)
        if existing is not None:
            # Saving over a name is how a person updates a view; refusing would
            # make them delete and recreate to change one filter.
            existing.query = data.query
            existing.is_default = data.is_default
            existing.updated_at = utc_now()
            view = await repo.save(existing)
        else:
            view = await repo.save(
                SavedView(
                    tenant_id=ctx.tenant_id,
                    workspace_id=ctx.workspace_id,
                    user_id=ctx.user_id,
                    surface=data.surface,
                    name=data.name,
                    query=data.query,
                    is_default=data.is_default,
                )
            )
        if view.is_default:
            await repo.clear_default(view.surface, except_id=view.id)
        return view

    async def update_saved_view(
        self,
        ctx: RequestContext,
        view_id: str,
        data: SavedViewUpdate,
    ) -> SavedView:
        """Rename a kept filter, repoint it, or make it the default."""
        repo = self.saved_view_repo_factory(ctx)
        view = await repo.get(view_id)
        if view is None:
            raise NotFoundError("Saved view not found")
        if data.name is not None:
            view.name = data.name
        if data.query is not None:
            view.query = data.query
        if data.is_default is not None:
            view.is_default = data.is_default
        view.updated_at = utc_now()
        saved = await repo.save(view)
        if saved.is_default:
            await repo.clear_default(saved.surface, except_id=saved.id)
        return saved

    async def delete_saved_view(self, ctx: RequestContext, view_id: str) -> None:
        """Drop one of the caller's kept filters."""
        repo = self.saved_view_repo_factory(ctx)
        view = await repo.get(view_id)
        if view is None:
            raise NotFoundError("Saved view not found")
        await repo.delete(view)

    async def list_pins(self, ctx: RequestContext) -> list[PinnedObject]:
        """List the caller's pinned objects, most recent first."""
        return await self.pin_repo_factory(ctx).list()

    async def create_pin(self, ctx: RequestContext, data: PinCreate) -> PinnedObject:
        """Pin an object, or return the existing pin unchanged."""
        repo = self.pin_repo_factory(ctx)
        existing = await repo.get_by_target(data.object_type, data.object_id)
        if existing is not None:
            return existing
        return await repo.save(
            PinnedObject(
                tenant_id=ctx.tenant_id,
                workspace_id=ctx.workspace_id,
                user_id=ctx.user_id,
                object_type=data.object_type,
                object_id=data.object_id,
                label=data.label,
            )
        )

    async def delete_pin(self, ctx: RequestContext, pin_id: str) -> None:
        """Unpin an object."""
        repo = self.pin_repo_factory(ctx)
        pin = await repo.get(pin_id)
        if pin is None:
            raise NotFoundError("Pin not found")
        await repo.delete(pin)
