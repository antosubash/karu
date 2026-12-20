"""Queue jobs (explicit allowlist, registered in bootstrap)."""

from renderfarm.jobs.assemble import AssembleRender
from renderfarm.jobs.publish import PublishThumbnail
from renderfarm.jobs.render_frame import RenderFrame

JOBS = (RenderFrame, AssembleRender, PublishThumbnail)

__all__ = ["JOBS", "AssembleRender", "PublishThumbnail", "RenderFrame"]
