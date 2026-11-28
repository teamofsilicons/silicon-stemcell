# Who is on call today. Real Python, called from pager.silicon.
import datetime

ROTA = ["+15550001", "+15550002", "+15550003"]


def oncall(day=None):
    day = day or datetime.date.today()
    return ROTA[day.isocalendar()[1] % len(ROTA)]
