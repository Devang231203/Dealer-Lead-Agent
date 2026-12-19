# Data sources for sales and marketing decisions at Indian car dealers

Desk research, 19 December 2026. It answers three questions: what data exists, whether a dealer may use it, and
which sources to connect first. It is not legal advice. Prices and rules change, so check them again before signing
anything.

## Recommendation

1. **Connect the dealer's own CRM or dealer management system (DMS) first.** It is the only source that shows who
   enquired, who followed up and who bought. Every other source needs it to be useful.
2. **Then Google Ads and Meta Ads.** Their APIs are documented and carry no fee that I found. Campaign totals
   contain no personal data.
3. **Then website analytics (GA4)**, to see which pages and campaigns lead to enquiries.
4. **Use FADA's monthly figures as free market context**, not for choosing leads.
5. **Do not plan around vehicle-owner data (VAHAN) or bought contact lists.** Access is uncertain and the consent
   risk is high.

Record consent from the first day. Without it, a lead can be contacted for only a short time (see "What the law
asks for").

## Comparison

| Source | Coverage | Match to a lead | Cost | Access and terms | Use it? |
|---|---|---|---|---|---|
| **Dealer CRM / DMS** | All enquiries the dealer records. Systems differ by car brand: Mercedes-Benz India's runs on Zoho CRM at all its dealerships [1] | Direct: it holds the phone number. Duplicates are the main problem | Varies by vendor. One 2026 guide gives ₹799 to ₹70,000 per user a month [2]* | Zoho and HubSpot have documented APIs. For a car maker's own DMS, ask the car maker: I found no public API | **Yes, first** |
| **Google Ads** | The dealer's own campaigns | By campaign, if each lead stores its campaign ID. For uploaded customer lists, Google says most match rates are 29% to 62% [3] | No API fee found. New projects start with test accounts only; the next level allows 2,880 operations a day on live accounts [4] | Uploaded lists must be first-party data, with consent where the law requires it [5] | **Yes** |
| **Meta Ads** | The dealer's own Facebook and Instagram campaigns | By campaign ID. I found no published match rate for uploaded lists | No API fee found | Needs the `ads_read` permission [6] | **Yes** |
| **Website analytics (GA4)** | Visitors to the dealer's site | Not by person: Google bans sending it personal data [7]. Join by campaign | Standard version is free, with 200,000 API tokens a day [8]* | Visitor consent should be handled on the site | **Yes, third** |
| **Car portals** (CarDekho, CarWale) | Buyers comparing brands | Direct: leads arrive with a phone number | Not published. Ask the account manager | No public promise of a lead API for every dealer [9]. Scraping the dealer panel can break the terms | **Yes, if the portal agrees to an export or API** |
| **FADA monthly retail data** | Nearly all of India: 1,469 of 1,470 transport offices in November 2026 [10]* | None: totals only | Free | Published reports. Read each disclaimer: Telangana has been missing from some figures [10]* [11] | **Yes, as context** |
| **VAHAN vehicle register** | National | Would be high, by registration number | Resellers list about ₹4 to ₹10 per check [12]* | A privacy group reports that sharing with private companies stopped on 1 October 2026 [13] | **No, until access is confirmed in writing** |
| **Bought contact lists** | Unknown | Unknown | Varies | The dealer could not prove consent | **No** |

\* Taken from a search summary or a vendor's page, not checked against an official source.

**Match rate is the weakest column.** Published figures are rare and come from the seller. Before paying for any
source, test it: take 500 known customers, count how many the source finds, and check 50 of those by hand.

## What the law asks for

**Calls and messages (TRAI).** The September 2026 amendment says a business may send commercial communication on the
basis of an enquiry **for seven days** from the enquiry. The enquiry must be in writing or digital, and kept in a
form that can be verified [14]. After that the dealer needs recorded consent. Older consents count only if they were
obtained in a verifiable way and registered on the telecom operators' platform. Promotional calls use the 140 number
series.

**Personal data (DPDP Act 2023).** The Rules were notified in November 2025 with 18 months to comply [15], which puts
the main duties in May 2027. The Act [16] says:

- Consent must be free, specific, informed and unambiguous, and given by a clear action (section 6(1)).
- Withdrawing it must be as easy as giving it (section 6(4)).
- The business must be able to prove it gave notice and received consent (section 6(10)).
- Data a person gave voluntarily may be used for the purpose they gave it for, until they object (section 7(a)). The
  Act's example is a person who asks a property broker for help. A car enquiry looks similar, but that is my reading.
- Penalties go up to ₹250 crore for weak security safeguards, and up to ₹50 crore for most other breaches.

## How this project applies it

[src/connectors/consent.py](../src/connectors/consent.py) checks every CRM contact before it can reach a call list:

| Situation | Decision |
|---|---|
| Consent withdrawn on any record with that phone number | Never contact |
| Consent granted, with a date | May contact |
| No consent, but a digital enquiry in the last 7 days | May contact until day 7 |
| No consent, and an older enquiry, a walk-in or a referral | Do not contact until consent is recorded |

In the mock run, 1,906 of 5,000 contacts were blocked
([results/connector_report.json](../results/connector_report.json)). The consent values are invented, so that share
says nothing about real dealers.

## What I could not confirm

- The full TRAI regulation and its start date. I read TRAI's press release.
- The terms of the transport ministry's August 2025 data-sharing policy. The official file did not load, so the VAHAN
  row rests on a privacy group's article.
- Whether the DPDP dates have moved since they were notified.
- Prices from CarDekho, CarWale and the car makers' DMS vendors. These need a phone call.

## Sources

1. [Autocar Pro: Mercedes-Benz India and Zoho launch SKYLine](https://www.autocarpro.in/NEWS/mercedes-benz-india-and-zoho-launch-skyline-dealer-management-system-129429)
2. [TeleCRM: Automotive CRM pricing guide 2026](https://telecrm.in/blog/automotive-crm-pricing/) (vendor)
3. [Google Ads: Customer Match best practices](https://support.google.com/google-ads/answer/10010286)
4. [Google Ads API: access levels](https://developers.google.com/google-ads/api/docs/api-policy/access-levels)
5. [Google Ads: Customer Match policy](https://support.google.com/adspolicy/answer/6299717?hl=en)
6. [Meta: Marketing API insights](https://developers.facebook.com/docs/marketing-api/insights)
7. [Google Analytics: avoid sending personal data](https://support.google.com/analytics/answer/6366371)
8. [Google Analytics Data API: quotas](https://developers.google.com/analytics/devguides/reporting/data/v1/quotas)
9. [RichAutomate: CarDekho and CarWale leads](https://richautomate.in/blog/cardekho-carwale-leads-whatsapp-auto-reply-india-2026) (vendor)
10. [Autocar Pro](https://autocarpro.in/news/india-passenger-vehicle-retail-sales-rise-1074-percent-to-474-lakh-units-in-november-136398) and [Moneylife](https://www.moneylife.in/article/indias-auto-retail-sales-hit-record-4172-lakh-in-november-2026-sales-cross-3-crore-mark/82372.html): FADA retail data, November 2026
11. [FADA: vehicle retail data, November 2025](https://www.fidcindia.org.in/wp-content/uploads/2025/12/FADA-releases-Nov25-Vehicle-Retail-Data_final.pdf)
12. [Gridlines](https://gridlines.io/products/rc-api) and [Message Central](https://www.messagecentral.com/product/ekyc-now/pricing/india) (vendors)
13. [Internet Freedom Foundation: Who reads your vehicle record?](https://internetfreedom.in/who-reads-your-vehicle-record-nic-gave-us-numbers-morth-gave-us-a-generic-webpage/), 20 October 2026
14. [TRAI press release 119 of 2026](https://www.trai.gov.in/sites/default/files/2026-09/PR_No119of2026.pdf), 18 September 2026
15. [Press Information Bureau: DPDP Rules 2025](https://static.pib.gov.in/WriteReadData/specificdocs/documents/2025/nov/doc20251117695301.pdf)
16. [Digital Personal Data Protection Act, 2023](https://prsindia.org/files/bills_acts/bills_parliament/2023/Digital_Personal_Data_Protection_Act,_2023.pdf)
