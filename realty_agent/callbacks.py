# Phase 6: after_tool_callback -> save lead_id in session state after register_lead/get_lead.
# Phase 7: before_tool_callback -> block book_visit without state["lead_id"]; inject lead_id.
# Phase 8: before_tool_callback -> allow run_select only for a single SELECT on properties.
