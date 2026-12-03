"""Read-only Tinyman V2 pool discovery.

A candidate is accepted only when its address is the deterministic LogicSig
address produced from Tinyman's published V2 template and its Indexer local
state confirms an opt-in to the official mainnet validator application.
"""
import base64
import hashlib
import logging
import struct
from typing import Any

import httpx

from .base import DexAdapter

log = logging.getLogger(__name__)

TINYMAN_MAINNET_VALIDATOR_APP_ID = 1002541853
