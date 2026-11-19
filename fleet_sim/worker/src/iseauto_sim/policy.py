"""Driving policies for the shuttle.

MetaDrive's ``ExpertPolicy`` samples its action from a Gaussian using numpy's
*global, unseeded* RNG (``expert(vehicle, deterministic=False)``), so two runs of
the same scenario seed diverge. The runner reseeds that RNG at every episode
start (see ``EpisodeRunner``), which makes the stochastic expert reproducible.
``DeterministicExpertPolicy`` drops the noise and always takes the mean action.
``IDMPolicy`` is MetaDrive's rule-based driver (Intelligent Driver Model for speed, lane
following and lane changes): a non-learned baseline to compare the expert against.
"""
from metadrive.examples import expert
from metadrive.policy.expert_policy import ExpertPolicy
from metadrive.policy.idm_policy import IDMPolicy


class DeterministicExpertPolicy(ExpertPolicy):
    def act(self, agent_id=None):
        action = expert(self.control_object, deterministic=True)
        self.action_info["action"] = action
        return action


POLICY_CLASSES = {
    "expert": ExpertPolicy,
    "expert_deterministic": DeterministicExpertPolicy,
    "idm": IDMPolicy,
}
