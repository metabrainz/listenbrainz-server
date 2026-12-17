""" Models for user's listen sources statistics.
    The listen sources show how many listens a user played with each music service or program
    in last week/month/year.
"""
from pydantic import BaseModel, NonNegativeInt, constr


class ListenSourceRecord(BaseModel):
    """ Each individual record for user's listen sources contains the name of the service or
        program, and the number of listens played with it.
    """
    source: constr(min_length=1)
    listen_count: NonNegativeInt
