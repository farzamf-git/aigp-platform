"""Host temporal fallback for internal, local, and non-Gateway actions.

Gateway-mediated MCP tool calls should use native AgentCore Dogwood temporal
policies and policy sessions. This evaluator remains necessary for internal
orchestration actions that never cross the AgentCore Gateway boundary.
"""


