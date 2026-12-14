"""Local single-tenant & Zero-Auth Demo `AuthScopeProvider` implementations for ForkOps Core."""

from .local import DemoReadOnlyAuthProvider, LocalSingleTenantAuthProvider

__all__ = ["DemoReadOnlyAuthProvider", "LocalSingleTenantAuthProvider"]
