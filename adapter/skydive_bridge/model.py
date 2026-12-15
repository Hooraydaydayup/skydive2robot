"""Only the XPolicyLab evaluation handshake is served. No model is loaded."""
from XPolicyLab.policy.GPT_6_Astra_Direct_EEF.inspect.model import Model as Handshake


class Model(Handshake):
    def get_action(self):
        raise RuntimeError("Submit one motion from the control page")

    def get_action_batch(self, env_idx_list=None):
        raise RuntimeError("Only one environment is supported")
