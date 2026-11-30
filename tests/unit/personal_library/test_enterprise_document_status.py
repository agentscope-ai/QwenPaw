"""企业资料列表只报告当前解析能力。"""

from qwenpaw.knowledge_base.enterprise import EnterpriseKnowledgeService


def test_enterprise_document_projection_reports_actual_extraction_mode():
    row = EnterpriseKnowledgeService._public(
        {"name": "报告.PDF", "size": 1, "sha256": "digest not exposed"}
    )

    assert row == {"name": "报告.PDF", "size": 1, "index_status": "on_demand"}
