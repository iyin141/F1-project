"""Tell the client which data source answered: header X-Data-Source and, for JSON objects, a data_source key.

Only set for /<year>/<round>/ URLs whose session was loaded in this process.
"""
import json
import re

from api.session import tracinginsights


class DataSourceMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        found = re.search(r"/(\d{4})/(\d+)/", request.path)
        source = tracinginsights.sources_used.get((int(found[1]), int(found[2]))) if found else None
        if source:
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
