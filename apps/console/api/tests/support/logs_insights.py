"""A fake CloudWatch Logs client: every Logs Insights query completes at once with the same rows."""
from __future__ import annotations


class FakeLogsInsights:
    def __init__(self, rows: list[dict[str, str]]) -> None:
        self.rows = rows

    def start_query(self, **_kwargs):
        return {"queryId": "q-1"}

    def get_query_results(self, queryId):  # noqa: N803 - the boto3 keyword
        return {"status": "Complete", "results": [[{"field": k, "value": v} for k, v in row.items()]
                                                   for row in self.rows]}
