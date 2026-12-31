# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Verbindung der Suche zu Elasticsearch, die einen Ausfall nur einmal abwartet (Issue #2076, Grundschutz++ TEST.3.1.7).

Eine Suchseite fragt Elasticsearch mehrmals: Filterzähler, Index für Index, unscharfe Nachsuche. Antwortet der Dienst gar
nicht mehr, wartete jede dieser Anfragen auf das Zeitlimit von zehn Sekunden, bevor die Seite auf die Suche in der
Datenbank auswich. ``AusfallTransport`` fragt deshalb nach einem Fehler ``PAUSE_SEKUNDEN`` lang nicht mehr und danach
zuerst mit einer kurzen Probe, ob der Dienst wieder lebt.
"""

from __future__ import annotations

import logging
import threading
from time import monotonic
from typing import Any

from elastic_transport import ConnectionError as ElasticConnectionError
from elastic_transport import ConnectionTimeout, Transport, TransportApiResponse

logger = logging.getLogger(__name__)

#: So lange fragt ein Prozess Elasticsearch nach einem Ausfall nicht mehr
PAUSE_SEKUNDEN = 10.0
#: So lange darf die Probe dauern. Sie rechnet nichts; ein Dienst, der sie nicht beantwortet, ist weg
PROBE_SEKUNDEN = 1.0


class AusfallTransport(Transport):
    """``Transport``, der sich einen Ausfall merkt. Der Client der Suche gilt je Prozess, der Zustand damit auch."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._pause_bis = 0.0
        self._unsicher = False
        self._sperre = threading.Lock()

    def perform_request(self, method: str, target: str, **kwargs: Any) -> TransportApiResponse:
        if monotonic() < self._pause_bis:
            raise ElasticConnectionError("Elasticsearch antwortete eben nicht, nächster Versuch in Kürze")
        if self._unsicher:
            self._probe()
        try:
            return super().perform_request(method, target, **kwargs)
        except ConnectionTimeout:
            # War nur diese Anfrage zu schwer, antwortet der Dienst auf die Probe, und die übrigen Suchen laufen weiter
            self._probe()
            raise
        except ElasticConnectionError:
            self._pausieren()
            raise

    def _probe(self) -> None:
        """Lebt der Dienst? Wenn nicht, beginnt eine Pause, und die Probe wirft ihre Ausnahme."""
        # Die Pause gilt schon während der Probe: Andere Anfragen warten nicht mit
        with self._sperre:
            self._pause_bis = monotonic() + PROBE_SEKUNDEN
        try:
            super().perform_request("HEAD", "/", request_timeout=PROBE_SEKUNDEN, max_retries=0)
        except (ConnectionTimeout, ElasticConnectionError):
            self._pausieren()
            raise
        with self._sperre:
            self._pause_bis = 0.0
            self._unsicher = False

    def _pausieren(self) -> None:
        with self._sperre:
            erster = not self._unsicher
            self._unsicher = True
            self._pause_bis = monotonic() + PAUSE_SEKUNDEN
        if erster:
            logger.warning("Elasticsearch antwortet nicht, gesucht wird vorerst in der Datenbank")
