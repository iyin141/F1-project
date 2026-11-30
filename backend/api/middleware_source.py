"""Tell the client which data source answered: header X-Data-Source and, for JSON objects, a data_source key.

Only set when a FastF1/TracingInsights session was loaded while handling the request.
"""
import json

from api.session import tracinginsights


class DataSourceMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        tracinginsights.sources_used.set(None)
        response = self.get_response(request)
        used = tracinginsights.sources_used.get()
        if used:
            source = tracinginsights.SOURCE if tracinginsights.SOURCE in used else "fastf1"
            response["X-Data-Source"] = source
            if "application/json" in response.get("Content-Type", "") and not getattr(response, "streaming", False):
                try:
                    body = json.loads(response.content)
                except ValueError:
                    return response
                if isinstance(body, dict) and "data_source" not in body:
                    body["data_source"] = source
                    response.content = json.dumps(body).encode()
                    response["Content-Length"] = str(len(response.content))
        return response
