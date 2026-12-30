---
name: icu-nurse-ireland
active: false                # example for another profession: set to true and edit to use it
pack: healthcare
daily_cap: 5
titles_include: [staff nurse, registered nurse, icu nurse, critical care nurse, clinical nurse]
titles_exclude: [clinical nurse manager, director of nursing, healthcare assistant, student]
max_years_required: 8
home: {country: Ireland, cities: [dublin, cork, galway, limerick, remote]}
markets:
  - {country: United Kingdom, priority: 2, cities: [london, manchester, birmingham], only_if_mentions_sponsorship: true}
signals:
  positive: [nmbi registration support, relocation package, visa sponsorship]
  negative: [eu citizens only, no sponsorship]
companies: data/healthcare_companies.yaml
---
Registered ICU nurse, five years in a tertiary hospital. Adult ICU or HDU roles in Ireland; the UK
only with sponsorship. Hospitals rarely use Greenhouse/Lever/Ashby, so most of these jobs arrive
through the inbox (data/inbox.jsonl) and are applied to by hand with the tailored CV.
