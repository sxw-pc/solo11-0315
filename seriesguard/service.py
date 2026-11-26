from . import cohorts, contracts, exports

APPLICATION_ID = 0x53475244
TITLE = "Telemetry series cardinality governor"
OPERATIONS = {**cohorts.OPERATIONS, **contracts.OPERATIONS, **exports.OPERATIONS}
