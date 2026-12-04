"""Input contract for 落叶季檐沟通水复验."""
from pydantic import BaseModel, ConfigDict, Field


SLUG = 'yangyang-gutter-flow-gradient'
TITLE = '落叶季檐沟通水复验'
METHOD = 'Huber 梯度提升树通水量回归'
TEAM = '枫渚社区物业两班地面落叶养护组'
WORKFLOW = '各段清叶后在地面汇流口登记试水，树冠遮挡、滤篮残留和排水段弯头让统一通过线难以代表实际通水量。反复查整条巡线占用班次，记录未区分低流量与测量外推。'
DOWNSTREAM = '给班长交接流量预测、保守下界和当班地面复验的分区清单。'
RESOURCE = 'gutter-flow-rechecks'
SAMPLE_FILE = 'fengzhu-ground-outlet-flow-G07.csv'
MIN_ROWS = 35


class Observation(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False, strict=True)
    id: str = Field(min_length=1, max_length=48, pattern=r"^[A-Za-z0-9._-]+$")
    zone: str = Field(min_length=1, max_length=32, pattern=r"^[A-Za-z0-9._-]+$")
    basket_fill_pct: float = Field(ge=0, le=100)
    canopy_cover_pct: float = Field(ge=0, le=100)
    bend_count: int = Field(ge=0, le=7)
    slope_pct: float = Field(ge=0, le=12)
    flush_rate_lpm: float = Field(ge=0, le=45)
    walk_minutes: float = Field(ge=0, le=60)
    flow_lpm: float = Field(ge=0, le=60)
    observed: int = Field(ge=0, le=1)


class Parameters(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False, strict=True)
    minimum_flow_lpm: float = Field(12, ge=6, le=20)


def normalize(rows):
    identifiers = {row["id"] for row in rows}
    if len(identifiers) != len(rows):
        raise ValueError("Observation IDs must be unique within a batch.")
    return rows


RULE = {"metric": 'holdout_gutter_mae_lpm', "operator": '<=', "threshold": 3.1,
        "success_action": 'assign_ground_outlet_rechecks', "fallback_action": 'check_gutter_basket_measurements'}


def handoff(result):
    value = result["metrics"][RULE["metric"]]
    eligible = value <= RULE["threshold"]
    return {
        **RULE, "observed": value, "eligible": eligible,
        "action": RULE["success_action"] if eligible else RULE["fallback_action"],
        "review_ids": [row["id"] for row in result["records"] if row["review"]],
    }
