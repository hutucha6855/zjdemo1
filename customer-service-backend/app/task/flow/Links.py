from dataclasses import dataclass


@dataclass
class StepLink():
    target:str

# 普通边  固定静态边
@dataclass
class StaticStepLink(StepLink):
    pass

# 条件边  if then
@dataclass
class ConditionStepLink(StepLink):
    condition:str

# else边
@dataclass
class ElseStepLink(StepLink):
    pass
