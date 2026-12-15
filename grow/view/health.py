import time

from django.conf import settings
from django.core.cache import cache
from django.db import connection
from drf_spectacular.utils import OpenApiResponse, extend_schema
from rest_framework import status
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from grow.serializer.schema.runs import HealthSerializer

START_TIME = time.time()


class HealthCheckView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    @extend_schema(
        responses={
            status.HTTP_200_OK: OpenApiResponse(
                HealthSerializer,
                description="`healthy`, or `degraded` when the cache check failed: non-admin song reads then fail.",
            ),
            status.HTTP_503_SERVICE_UNAVAILABLE: OpenApiResponse(
                HealthSerializer, description="The database check failed."
            ),
        }
    )
    def get(self, request):
        health_status = {
            "status": "healthy",
            "version": settings.APP_VERSION,
            "commit": settings.GIT_COMMIT,
            "uptime_seconds": int(time.time() - START_TIME),
            "checks": {},
        }

        db_healthy = self._check_database(health_status)
        cache_healthy = self._check_cache(health_status)

        if not db_healthy:
            health_status["status"] = "unhealthy"
            return Response(health_status, status=status.HTTP_503_SERVICE_UNAVAILABLE)

        # Redis backs the songs-list throttle, so non-admin song reads fail closed without it. Still
        # answer 200: deploy gates and container probes read the status code, and restarting or
        # rolling back the API cannot fix Redis. Monitors read `status` instead.
        if not cache_healthy:
            health_status["status"] = "degraded"

        return Response(health_status, status=status.HTTP_200_OK)

    def _check_database(self, health_status):
        try:
            with connection.cursor() as cursor:
                cursor.execute("SELECT 1")

            health_status["checks"]["database"] = {"status": "ok", "vendor": connection.vendor}
            return True

        except Exception as e:
            health_status["checks"]["database"] = {"status": "error", "message": str(e)}
            return False

    def _check_cache(self, health_status):
        try:
            test_key = "health_check_test"
            cache.set(test_key, "ok", timeout=10)
            result = cache.get(test_key)

        except Exception as e:
            health_status["checks"]["cache"] = {"status": "error", "message": str(e)}
            return False

        if result != "ok":
            health_status["checks"]["cache"] = {
                "status": "error",
                "message": "The cache did not return the written value.",
            }
            return False

        health_status["checks"]["cache"] = {"status": "ok"}
        return True
