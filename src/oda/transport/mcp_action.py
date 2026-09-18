"""Adapt the canonical Action contract without FastMCP filling omitted fields.

Field presence is significant for the mutually exclusive Action request forms.
Keep raw input validation inside the shared error envelope, instead of letting
SDK defaults turn an omitted business argument into an explicitly supplied null.
The small metadata adapter is covered by MCP schema and call acceptance tests.
"""

from mcp.server.fastmcp.utilities.func_metadata import FuncMetadata
from mcp.types import ToolAnnotations

from ..abox.actions.contracts import ActionToolResult, InvokeActionRequest
from .rest.contracts import tool_description
from .rest.envelope import guard


class _ActionMetadata(FuncMetadata):
    async def call_fn_with_arg_validation(
        self, fn, fn_is_async, arguments_to_validate, arguments_to_pass_directly,
    ):
        return fn(arguments_to_validate)


def register_action_tool(mcp, service, *, employee_auth=None) -> None:
    @guard
    def invoke_action(arguments: dict) -> ActionToolResult:
        request = InvokeActionRequest.model_validate(arguments)
        actor = None
        if employee_auth is not None:
            from .mcp_auth import authorized_action_actor

            actor = authorized_action_actor(employee_auth, service, request)
        with service.admit_tool("invoke_action", mode=request.mode):
            return service.invoke_public_action(_actor=actor, **request.model_dump(exclude_unset=True))

    mcp.add_tool(invoke_action, description=tool_description("invoke_action"), annotations=ToolAnnotations(
        readOnlyHint=False, destructiveHint=True, idempotentHint=False, openWorldHint=True,
    ))
    tool = mcp._tool_manager.get_tool("invoke_action")
    tool.parameters = InvokeActionRequest.model_json_schema()
    tool.fn_metadata = _ActionMetadata(
        arg_model=tool.fn_metadata.arg_model,
        output_schema=ActionToolResult.model_json_schema(), output_model=ActionToolResult,
    )
