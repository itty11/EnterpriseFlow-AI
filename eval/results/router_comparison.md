# Router comparison (held-out requests)

32 requests, frozen clock 2026-12-01. Routing only: intents and filters.
Provenance: assistant-drafted (not independent); replace with your own wording before quoting results.

| Router | n | Intent acc. | Filter exact | Both correct | Filter micro-F1 |
|---|---|---|---|---|---|
| rules | 32 | 75.0% | 78.1% | 65.6% | 0.915 |

## Misses: rules (11)
- "which complaints blew past their SLA?"  
  expected ['SQL_RETRIEVAL'] {'overdue_only': True}  
  got      ['SQL_RETRIEVAL'] {}
- "refunds over 2 weeks old that nobody has closed"  
  expected ['SQL_RETRIEVAL'] {'unresolved_only': True, 'categories': ['REFUND'], 'min_age_days': 14}  
  got      ['SQL_RETRIEVAL'] {'categories': ['REFUND'], 'min_age_days': 14}
- "show premium customer complaints that are still waiting on us"  
  expected ['SQL_RETRIEVAL'] {'unresolved_only': True, 'customer_tiers': ['PREMIUM']}  
  got      ['SQL_RETRIEVAL'] {'customer_tiers': ['PREMIUM']}
- "what's outstanding over 30 days?"  
  expected ['SQL_RETRIEVAL'] {'unresolved_only': True, 'min_age_days': 30}  
  got      ['OUT_OF_SCOPE'] {}
- "brief me on technical issues that are still open"  
  expected ['SQL_RETRIEVAL', 'ANALYSIS', 'REPORT'] {'unresolved_only': True, 'categories': ['TECHNICAL']}  
  got      ['SQL_RETRIEVAL'] {'unresolved_only': True, 'categories': ['TECHNICAL']}
- "draft something to send up the chain about unresolved enterprise complaints older than 5 days"  
  expected ['SQL_RETRIEVAL', 'ANALYSIS', 'REPORT', 'ESCALATION'] {'unresolved_only': True, 'customer_tiers': ['ENTERPRISE'], 'min_age_days': 5}  
  got      ['SQL_RETRIEVAL'] {'unresolved_only': True, 'min_age_days': 5, 'customer_tiers': ['ENTERPRISE']}
- "escalate the urgent ones that are still open"  
  expected ['SQL_RETRIEVAL', 'ANALYSIS', 'REPORT', 'ESCALATION'] {'unresolved_only': True, 'priorities': ['HIGH']}  
  got      ['SQL_RETRIEVAL'] {'unresolved_only': True, 'priorities': ['HIGH']}
- "how many days do we have to fix a medium priority complaint?"  
  expected ['POLICY_QA'] {}  
  got      ['SQL_RETRIEVAL'] {'priorities': ['MEDIUM']}
- "who's in charge of payment disputes"  
  expected ['POLICY_QA'] {}  
  got      ['SQL_RETRIEVAL'] {'categories': ['PAYMENT']}
- "what do we tell a customer who's furious about a late parcel"  
  expected ['POLICY_QA'] {}  
  got      ['SQL_RETRIEVAL'] {'categories': ['DELIVERY']}
- "up to what amount can a team lead give as compensation"  
  expected ['POLICY_QA'] {}  
  got      ['CLARIFY'] {}