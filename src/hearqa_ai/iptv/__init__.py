"""IPTV backend — server-side M3U + XMLTV parsing, DynamoDB cache, refresher.

Phase 4 of the Home-mode plan (Wave D.2). Replaces the client-side
parsing the frontend was doing on every cold load. Major wins:
  - Mid-range phones no longer parse 50–200 MB XMLTV files in the main
    thread (3–8s saved per visit, plus battery).
  - Per-user IPTV provider rate-limit exposure is gone — single shared
    cache.
  - Server-side health checks flag broken channels before the user does.
  - Foundation for Adi's iptv.tune(intent) tool.

DDB schema (lives in the single hearqa-ai-main table):
  - PK=IPTV#SRC#{sourceId}, SK=META           → source descriptor
  - PK=IPTV#SRC#{sourceId}, SK=CHAN#{tvgId}   → channel record
  - PK=IPTV#CHAN#{canonical}, SK=PROG#{startEpoch}  → programme (EPG)
  - PK=IPTV#USER#{userId}, SK=FAV#{canonical}       → favourites
"""

from hearqa_ai.iptv.m3u_parser import IptvChannel, parse_m3u
from hearqa_ai.iptv.xmltv_parser import XmltvProgramme, iter_programmes

__all__ = ["IptvChannel", "XmltvProgramme", "iter_programmes", "parse_m3u"]
