"""Official ml_forecast@v1 multi-model statistical forecasting engine (ForkOps 16 Phase 1)."""

from .compute import compute_ml_forecast
from .views import (
    ML_FORECAST_CONFIG_SCHEMA,
    ML_FORECAST_CONTEXT,
    ML_FORECAST_DEFAULT_CONFIG,
    ML_FORECAST_DEFAULT_SCENARIOS,
    ML_FORECAST_DEFAULT_VIEWS,
    ML_FORECAST_DEFAULT_WORKFLOWS,
    ML_FORECAST_OUTPUTS_SCHEMA,
)

__all__ = [
    "ML_FORECAST_CONFIG_SCHEMA",
    "ML_FORECAST_CONTEXT",
    "ML_FORECAST_DEFAULT_CONFIG",
    "ML_FORECAST_DEFAULT_SCENARIOS",
    "ML_FORECAST_DEFAULT_VIEWS",
    "ML_FORECAST_DEFAULT_WORKFLOWS",
    "ML_FORECAST_OUTPUTS_SCHEMA",
    "compute_ml_forecast",
]
