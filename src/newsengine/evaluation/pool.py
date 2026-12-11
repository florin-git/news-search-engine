"""Pooling for hand grading: merge the top results of several systems into one list.

Grading the union of every system's top k (instead of one system's) keeps the labels
fair to all systems. Existing grades are kept, so pooling again after adding a system
only asks for the new documents.
"""

from collections.abc import Mapping
from datetime import datetime

from newsengine.evaluation.datasets import Dataset, EvalQuery, Judgment
from newsengine.search import Query, Searcher


def pool_for_grading(
    dataset: Dataset,
    searchers: Mapping[str, Searcher],
    depth: int = 10,
    default_as_of: datetime | None = None,
) -> Dataset:
    """Return `dataset` with every query's judgments extended by the pooled top `depth`.

    New documents get `grade=None` plus title, time and snippet to help the grader.
    Queries without `as_of` get `default_as_of`, so later runs see the same documents.
    """
    pooled_queries = []
    for query in dataset.queries:
        as_of = query.as_of or default_as_of
        judgments = {j.url: j for j in query.judgments}
        for searcher in searchers.values():
            response = searcher.search(Query(query.text, k=depth, as_of=as_of))
            for result in response.results:
                judgments.setdefault(
                    result.url,
                    Judgment(
                        url=result.url,
                        grade=None,
                        published_at=result.published_at,
                        title=result.title,
                        snippet=result.snippet,
                    ),
                )
        pooled_queries.append(
            EvalQuery(
                id=query.id,
                text=query.text,
                kind=query.kind,
                as_of=as_of,
                judgments=tuple(judgments.values()),
            )
        )
    return Dataset(
        name=dataset.name,
        queries=tuple(pooled_queries),
        created_at=dataset.created_at,
        description=dataset.description,
        metadata={**dataset.metadata, "pooled_from": sorted(searchers), "pool_depth": depth},
    )


def ungraded_count(dataset: Dataset) -> int:
    return sum(1 for q in dataset.queries for j in q.judgments if j.grade is None)
