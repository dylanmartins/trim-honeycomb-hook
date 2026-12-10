# Results

| COUNT |
| --- |
| 144468 |


# Time Series

Each point is one bucket at its start time. The brackets give the observed min and max. Lines do not connect across empty buckets. For COUNT, COUNT_DISTINCT and SUM, an empty bucket is 0. The brackets do not include these zeros.

```
COUNT [757 - 15976] last 2685 (partial: 10min41s of 15min), 15min buckets, first bucket partial (4min19s of 15min)
15976┤                                                                                            ·
     │                                                                                           · ·
     │                                                                                           ·  ·
     │                                                                                          ·    ·
     │                                 ····           ·······            ···                    ·    ·
     │                               ··    ·         ·       ··         ·   ·                  ·     ·
     │                              ·       ·       ·          ·       ·     ··                ·      ·
     │     ····                   ··         ·······            ··    ·        ··             ·        ······
     │    ·    ·                ··                                ····           ····         ·              ··
     │   ·      ········       ·                                                     ··      ·                 ···
     │  ·               ·    ··                                                        ······                     ····
  757┤··                 ····
     └───────────────────────────────────┬─────────────────────────────────────┬─────────────────────────────────────┬───
                                 2026-12-10T08:00Z                          10:00Z                                12:00Z
```

---
Metadata:
  query_run_pk: ab-456
  query_url: "https://ui.honeycomb.io/example-team/environments/staging/datasets/example-svc/result/ab-456"
