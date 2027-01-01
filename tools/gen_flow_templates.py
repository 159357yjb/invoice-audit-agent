# -*- coding: utf-8 -*-
"""生成两套一键模板 BPMN XML（三级标准审批 / 三级风险分层）。

合规约束（对应前端 lintBpmnDiagram 与 Activiti 可执行流程校验）：
1. process id 固定 expenseApproval
2. AI 初审后直接进入 managerReview，不按 auditVerdict 自动放行
3. 三级串行：managerReview → financeReview → cashierReview
   assignee 使用流程变量 ${managerAssignee} / ${financeAssignee} / ${cashierAssignee}
4. 每级后 exclusiveGateway：通过边 ${decision == 'approve'}，默认流指向驳回且不带 conditionExpression
5. 任一级驳回直达 recordReject；DI 画布宽度 >= 1400
6. 禁止 manualReview / assignee="reviewer"
"""
import io, os

HEADER = '''<?xml version="1.0" encoding="UTF-8"?>
<definitions xmlns="http://www.omg.org/spec/BPMN/20100524/MODEL"
             xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance"
             xmlns:activiti="http://activiti.org/bpmn"
             xmlns:bpmndi="http://www.omg.org/spec/BPMN/20100524/DI"
             xmlns:dc="http://www.omg.org/spec/DD/20100524/DC"
             xmlns:di="http://www.omg.org/spec/DD/20100524/DI"
             targetNamespace="http://example.com/invoice-audit">
'''

def flow(fid, src, dst, cond=None, name=None):
    n = ' name="%s"' % name if name else ''
    if cond:
        return ('    <sequenceFlow id="%s" sourceRef="%s" targetRef="%s"%s>'
                '<conditionExpression xsi:type="tFormalExpression">%s</conditionExpression>'
                '</sequenceFlow>\n' % (fid, src, dst, n, cond))
    return '    <sequenceFlow id="%s" sourceRef="%s" targetRef="%s"%s/>\n' % (fid, src, dst, n)

def shape(bid, ref, x, y, w, h, marker=False):
    m = ' isMarkerVisible="true"' if marker else ''
    return '    <bpmndi:BPMNShape id="%s" bpmnElement="%s"%s><dc:Bounds x="%d" y="%d" width="%d" height="%d"/></bpmndi:BPMNShape>\n' % (bid, ref, m, x, y, w, h)

def edge(eid, ref, pts):
    p = ''.join('      <di:waypoint x="%d" y="%d"/>\n' % (x, y) for x, y in pts)
    return '    <bpmndi:BPMNEdge id="%s" bpmnElement="%s">\n%s    </bpmndi:BPMNEdge>\n' % (eid, ref, p)

def wrap(process_body, diagram_body):
    return (HEADER + process_body + '</process>\n'
            + '  <bpmndi:BPMNDiagram id="BPMNDiagram_expenseApproval">\n'
            + '    <bpmndi:BPMNPlane bpmnElement="expenseApproval" id="BPMNPlane_expenseApproval">\n'
            + diagram_body
            + '    </bpmndi:BPMNPlane>\n  </bpmndi:BPMNDiagram>\n</definitions>\n')

def _three_tier(name, risk_gateway=False):
    """三级串行审批链；risk_gateway=True 时在 AI 后加金额分层标注网关（仍全部走三级串行）。"""
    p = '  <process id="expenseApproval" name="%s" isExecutable="true">\n' % name
    p += '    <startEvent id="start" name="开始"/>\n'
    p += flow('flowStart', 'start', 'aiReview')
    p += '    <serviceTask id="aiReview" name="AI 自动审核" activiti:class="com.example.audit.delegate.AiReviewDelegate"/>\n'
    if risk_gateway:
        p += flow('flowAiToAmountGateway', 'aiReview', 'amountGateway')
        p += '    <exclusiveGateway id="amountGateway" name="风险分层标注" default="flowAmountStandard"/>\n'
        p += flow('flowAmountSmall', 'amountGateway', 'managerReview', '${amount &lt; 500}', '小额三级')
        p += flow('flowAmountStandard', 'amountGateway', 'managerReview', None, '常规三级')
    else:
        p += flow('flowAiToManager', 'aiReview', 'managerReview')
    p += '    <userTask id="managerReview" name="部门经理审批" activiti:assignee="${managerAssignee}"/>\n'
    p += flow('flowManagerToGateway', 'managerReview', 'managerGateway')
    p += '    <exclusiveGateway id="managerGateway" name="经理结论分支" default="flowManagerReject"/>\n'
    p += flow('flowManagerApprove', 'managerGateway', 'financeReview', "${decision == 'approve'}", '通过')
    p += flow('flowManagerReject', 'managerGateway', 'recordReject', None, '驳回')
    p += '    <userTask id="financeReview" name="财务审批" activiti:assignee="${financeAssignee}"/>\n'
    p += flow('flowFinanceToGateway', 'financeReview', 'financeGateway')
    p += '    <exclusiveGateway id="financeGateway" name="财务结论分支" default="flowFinanceReject"/>\n'
    p += flow('flowFinanceApprove', 'financeGateway', 'cashierReview', "${decision == 'approve'}", '通过')
    p += flow('flowFinanceReject', 'financeGateway', 'recordReject', None, '驳回')
    p += '    <userTask id="cashierReview" name="出纳审批" activiti:assignee="${cashierAssignee}"/>\n'
    p += flow('flowCashierToGateway', 'cashierReview', 'cashierGateway')
    p += '    <exclusiveGateway id="cashierGateway" name="出纳结论分支" default="flowCashierReject"/>\n'
    p += flow('flowCashierApprove', 'cashierGateway', 'recordPass', "${decision == 'approve'}", '通过')
    p += flow('flowCashierReject', 'cashierGateway', 'recordReject', None, '驳回')
    p += '    <serviceTask id="recordPass" name="记录通过" activiti:class="com.example.audit.delegate.RecordResultDelegate"/>\n'
    p += flow('flowPassEnd', 'recordPass', 'endApproved')
    p += '    <serviceTask id="recordReject" name="记录驳回" activiti:class="com.example.audit.delegate.RecordResultDelegate"/>\n'
    p += flow('flowRejectEnd', 'recordReject', 'endRejected')
    p += '    <endEvent id="endApproved" name="通过结束"/>\n'
    p += '    <endEvent id="endRejected" name="驳回结束"/>\n'

    d = shape('shape_start', 'start', 40 if risk_gateway else 60, 250, 36, 36)
    d += shape('shape_aiReview', 'aiReview', 130 if risk_gateway else 150, 236, 110, 64)
    if risk_gateway:
        d += shape('shape_amountGateway', 'amountGateway', 300, 243, 50, 50, True)
        d += shape('shape_managerReview', 'managerReview', 420, 180, 120, 64)
        mgr_gw_x = 595
        fin_x = 700
        fin_gw_x = 875
        cash_x = 980
        cash_gw_x = 1155
        out_x = 1260
        end_x = 1430
    else:
        d += shape('shape_managerReview', 'managerReview', 320, 180, 120, 64)
        mgr_gw_x = 575
        fin_x = 680
        fin_gw_x = 855
        cash_x = 960
        cash_gw_x = 1135
        out_x = 1240
        end_x = 1410   # 画布右边界 1410+36 ≥ 1400
    d += shape('shape_managerGateway', 'managerGateway', mgr_gw_x, 187, 50, 50, True)
    d += shape('shape_financeReview', 'financeReview', fin_x, 180, 120, 64)
    d += shape('shape_financeGateway', 'financeGateway', fin_gw_x, 187, 50, 50, True)
    d += shape('shape_cashierReview', 'cashierReview', cash_x, 180, 120, 64)
    d += shape('shape_cashierGateway', 'cashierGateway', cash_gw_x, 187, 50, 50, True)
    d += shape('shape_recordPass', 'recordPass', out_x, 90, 110, 64)
    d += shape('shape_recordReject', 'recordReject', out_x, 300, 110, 64)
    d += shape('shape_endApproved', 'endApproved', end_x, 104, 36, 36)
    d += shape('shape_endRejected', 'endRejected', end_x, 314, 36, 36)

    d += edge('edge_flowStart', 'flowStart', [(76 if risk_gateway else 96, 268), (130 if risk_gateway else 150, 268)])
    if risk_gateway:
        d += edge('edge_flowAiToAmountGateway', 'flowAiToAmountGateway', [(240, 268), (300, 268)])
        d += edge('edge_flowAmountSmall', 'flowAmountSmall', [(350, 268), (385, 244), (420, 212)])
        d += edge('edge_flowAmountStandard', 'flowAmountStandard', [(325, 293), (325, 340), (480, 340), (480, 212)])
    else:
        d += edge('edge_flowAiToManager', 'flowAiToManager', [(260, 268), (320, 212)])
    d += edge('edge_flowManagerToGateway', 'flowManagerToGateway', [(540 if risk_gateway else 440, 212), (mgr_gw_x, 212)])
    d += edge('edge_flowManagerApprove', 'flowManagerApprove', [(mgr_gw_x + 50, 212), (fin_x, 212)])
    d += edge('edge_flowManagerReject', 'flowManagerReject', [(mgr_gw_x + 25, 237), (mgr_gw_x + 25, 332), (out_x, 332)])
    d += edge('edge_flowFinanceToGateway', 'flowFinanceToGateway', [(fin_x + 120, 212), (fin_gw_x, 212)])
    d += edge('edge_flowFinanceApprove', 'flowFinanceApprove', [(fin_gw_x + 50, 212), (cash_x, 212)])
    d += edge('edge_flowFinanceReject', 'flowFinanceReject', [(fin_gw_x + 25, 237), (fin_gw_x + 25, 332), (out_x, 332)])
    d += edge('edge_flowCashierToGateway', 'flowCashierToGateway', [(cash_x + 120, 212), (cash_gw_x, 212)])
    d += edge('edge_flowCashierApprove', 'flowCashierApprove', [(cash_gw_x + 50, 212), (out_x - 30, 212), (out_x - 30, 122), (out_x, 122)])
    d += edge('edge_flowCashierReject', 'flowCashierReject', [(cash_gw_x + 50, 212), (out_x - 30, 212), (out_x - 30, 332), (out_x, 332)])
    d += edge('edge_flowPassEnd', 'flowPassEnd', [(out_x + 110, 122), (end_x, 122)])
    d += edge('edge_flowRejectEnd', 'flowRejectEnd', [(out_x + 110, 332), (end_x, 332)])
    return wrap(p, d)


def tiered():
    """三级标准审批：AI 初审 → 经理 → 财务 → 出纳。"""
    return _three_tier('AI 报销审批流（AI 初审 + 三级人工审批）', False)


def risk():
    """三级风险分层：金额分层标注后仍走三级串行人工审批。"""
    return _three_tier('AI 报销审批流（三级风险分层）', True)


out_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'generated')
os.makedirs(out_dir, exist_ok=True)
for name, func in [('flow-tiered.bpmn20.xml', tiered), ('flow-risk.bpmn20.xml', risk)]:
    path = os.path.join(out_dir, name)
    with io.open(path, 'w', encoding='utf-8') as f:
        f.write(func())
    print('written:', path)
