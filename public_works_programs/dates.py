import datetime
from zoneinfo import ZoneInfo

from public_works_programs.apps import PublicWorksProgramsConfig


def local_today():
    """
    Today's date where the work is done. The server's clock is UTC, so around midnight its date differs
    from the country's: a record dated "today" there must not be refused as lying in the future.
    """
    zone = PublicWorksProgramsConfig.time_zone or "Africa/Dar_es_Salaam"
    return datetime.datetime.now(ZoneInfo(zone)).date()
