# Freshness in news search: established practice and our choices

Background for decisions D16 and D17 in [DESIGN.md](../DESIGN.md). It lists ideas that have been in production use for years (search engine features, public statements by large search providers, well-cited papers from industry labs), what we took from each, and what we left out on purpose. Last updated: 2026-12-12.

## Summary

| Practice | Who does it | Our choice | Why |
|---|---|---|---|
| Freshness depends on the query | Google "Query Deserves Freshness" (2007) and freshness update (2011); Yahoo recency ranking (Dong et al., WSDM 2010) | Rule-based time intent: recent / neutral / evergreen, plus explicit windows ("today") | No query logs to train a classifier. Rules are readable and cheap. |
| Detect hot topics from bursts of coverage | Burst detection (Kleinberg, KDD 2002); news intent changes over time (Diaz, WSDM 2009) | Not yet | Needs a baseline of normal coverage: our corpus spans only a few days. First candidate to add. |
| Score = relevance × time decay | Elasticsearch/OpenSearch `function_score` decay, Solr `recip(ms(NOW,date))`, Vespa `freshness()`; exponential recency prior (Li & Croft, CIKM 2003) | `score × ((1 − w) + w · 0.5^(age / half-life))` | Standard form. The `(1 − w)` floor keeps relevance in charge (same idea as Solr's `sum(recip(...), 1)`). |
| Learn the relevance/freshness trade-off | Learning to rank with freshness (Dai, Shokouhi, Davison, SIGIR 2011); from clicks for news search (Wang et al., WWW 2012) | Fixed weights, tuned on synthetic sets | No labels or clicks. This is the path once they exist. |
| Group articles into stories, rank stories | Topic Detection and Tracking (DARPA, 1996-2004): single-pass clustering; Google News patents and public ranking factors (freshness, prominence, authority) | Single-pass story clustering; `dedupe` keeps one article per story; `story_size` stored | Simple and deterministic. Story ranking by prominence and source authority is not built yet. |
| Keep the index fresh | Refresh rate per source from its change rate (Cho & Garcia-Molina, ACM TODS 2003); incremental indexing (Google Percolator/Caffeine, OSDI 2010); real-time index (Twitter Earlybird, ICDE 2012) | Fixed 15-minute polling of all feeds; live check under study | Simplest. Adaptive polling is the established next step. |
| Decide at query time whether to add live/news results | Vertical selection (Arguello, Diaz et al., SIGIR 2009); news integration (Diaz, WSDM 2009) | Live RSS check: experiment (see DESIGN.md, section 11) | Production systems mostly keep the index fresh instead; a live check is a fallback. |

## Notes per topic

**Query-dependent freshness.** Google described "Query Deserves Freshness" in 2007: decide per query whether users want new results, mostly when a topic is trending. Its 2011 freshness update said "different searches have different freshness needs". Yahoo's recipe (Dong et al., 2010): a high-precision classifier finds recency-sensitive queries, and only those go to a ranker trained with recency features; the paper also proposes metrics for such queries.

**Hot-topic detection.** Kleinberg's burst detection (2002) is the standard algorithm, with maintained implementations. Diaz (2009) showed that whether a query has news intent changes over time for the same query. A simple version for us: compare how many matching articles appeared in the last 24 h with the usual rate for those terms.

**Combining scores.** All major engines ship a built-in for relevance × decay. Practitioners recommend a gentler decay for search than for feeds, and A/B tests before changing it. Li & Croft (2003) give the theory: an exponential prior on document age does as well as or better than hand-tuned recency rules.

**Learning the trade-off.** Dai et al. (2011) learn per query how much freshness matters. Wang et al. (2012, Yahoo News) model clicks as depending on both relevance and freshness, and beat standard learning-to-rank models that use one fixed trade-off.

**Stories.** TDT defined detecting and tracking news events; its standard method was single-pass clustering of arriving stories, which is what we do (D16). Streaming first story detection with hashing (Petrović et al., NAACL 2010) is the usual way to scale it. Google News publicly lists relevance, prominence (how widely a story is covered), authoritativeness and freshness ("how recently the content was published and how important this is in the context of the subject") among its factors; its patents rank clusters by recency, source quality and importance.

**Index freshness.** Cho & Garcia-Molina model page changes as random events with a per-page rate and derive the best revisit rate per page. Percolator made Google's results about 50% fresher by updating the index one document at a time. Twitter's Earlybird made tweets searchable within about 10 s; there "the temporal signal remains dominant".

## Left out on purpose (keep it simple)

- Learned intent classifiers and learning-to-rank on freshness: need logs or labels.
- Burst detection: wait for a longer collection.
- Source authority prior: needs a defensible source list; easy to bias.
- Push ingestion (WebSub) and incremental story assignment: only needed at a larger scale.

## References

- Dong et al., *Towards Recency Ranking in Web Search*, WSDM 2010. https://videolectures.net/wsdm2010_dong_trr/
- Google, *Giving you fresher, more recent search results*, 2011. https://search.googleblog.com/2011/11/giving-you-fresher-more-recent-search.html
- Dai, Shokouhi, Davison, *Learning to Rank for Freshness and Relevance*, SIGIR 2011. https://www.microsoft.com/en-us/research/wp-content/uploads/2011/01/Dai2011.pdf
- Wang et al., *Joint Relevance and Freshness Learning from Clickthroughs for News Search*, WWW 2012. https://www.cs.virginia.edu/~hw5x/paper/p579.pdf
- Li & Croft, *Time-Based Language Models*, CIKM 2003. https://ciir-publications.cs.umass.edu/pub/web/getpdf.php?id=296
- Efron & Golovchinsky, *Estimation Methods for Ranking Recent Information*, SIGIR 2011. https://experts.illinois.edu/en/publications/estimation-methods-for-ranking-recent-information/
- Kleinberg, *Bursty and Hierarchical Structure in Streams*, KDD 2002. https://cs.cmu.edu/~wcohen/10-802/fixed/Kleinberg%2C_KDD_2002.html
- Diaz, *Integration of News Content into Web Results*, WSDM 2009. https://ir.webis.de/anthology/2009.wsdm_conference-2009.22
- Arguello, Diaz, Callan, Crespo, *Sources of Evidence for Vertical Selection*, SIGIR 2009. https://ir.webis.de/anthology/2009.sigirconf_conference-2009.41
- Elasticsearch, *Decay functions*. https://www.elastic.co/guide/en/elasticsearch/guide/current/decay-functions.html
- Solr, *Function queries*. https://solr.apache.org/guide/8_9/function-queries.html
- Vespa, *Rank feature reference* (`freshness`). https://docs.vespa.ai/en/reference/rank-features.html
- Google News, *Ranking within Google News*. https://support.google.com/news/publisher-center/answer/9606702?hl=en
- Google patent US7568148, *Methods and apparatus for clustering news content*. https://patents.google.com/patent/US7568148
- Allan et al., *Topic Detection and Tracking Pilot Study: Final Report*, 1998. https://www.cs.cmu.edu/~jgc/publication/Topic_Detection_Tracking_Pilot_DARPA_1998.pdf
- Petrović, Osborne, Lavrenko, *Streaming First Story Detection with Application to Twitter*, NAACL 2010. https://aclanthology.org/N10-1021.xml
- Cho & Garcia-Molina, *Effective Page Refresh Policies for Web Crawlers*, ACM TODS 2003. https://www.springerprofessional.de/doi/10.1145/958942.958945
- Peng & Dabek, *Large-scale Incremental Processing Using Distributed Transactions and Notifications* (Percolator), OSDI 2010. https://research.google/pubs/pub36726/
- Busch et al., *Earlybird: Real-Time Search at Twitter*, ICDE 2012. https://cs.uwaterloo.ca/~jimmylin/publications/Busch_etal_ICDE2012.pdf
- Campos et al., *Survey of Temporal Information Retrieval and Related Applications*, ACM Computing Surveys 2014. https://dias.users.greyc.fr/publications/cs2014.pdf
