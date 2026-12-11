"""Conversation-first final delivery; model work and user decisions stay separate."""
import argparse
import contextlib
import copy
from datetime import datetime,timezone
import hashlib
import io
import json
from pathlib import Path
from types import SimpleNamespace

GOOD={'pass','recorded','unused'}
UNRESOLVED={'uncertain','missing','error','not_run'}
TARGET={'actual','pcb','position'}

def revision(manifest,data):
    return hashlib.sha256(json.dumps([manifest['fingerprint'],data],sort_keys=True,ensure_ascii=False).encode()).hexdigest()

def summarize(root):
    import native_session as n
    root=Path(root).resolve();manifest=n.read(root/'manifest.json');data=n.read(root/'evidence.json')
    n.validate(root,manifest,data)
    inventory={r['id']:r for r in data['inventory']};numbers={};count=0
    for r in data['inventory']:
        if r['kind']=='component':count+=1;numbers[r['id']]=count
    cards=[]
    for f in data['findings']:
        human=f.get('human',{});review=f.get('review',{});row=inventory.get(f.get('item_id'),{})
        cards.append({'id':f['id'],'component_number':numbers.get(f.get('item_id')),
          'category':f['category'],'name':row.get('name',f.get('title','')),
          'automatic_status':f['status'],'final_status':n.effective(f),
          'reviewed':review.get('performed') is True,'review_method':review.get('method',''),
          'review_observation':review.get('observation',''),'review_previous_status':review.get('previous_status',''),
          'human_confirmed':bool(human),'human_note':human.get('note',''),'reason':f['reason']})
    incomplete=[s for s,v in data['stages'].items() if v['status'] not in ('complete','not_selected')
                and not(s in ('baseline_text','baseline_images') and 'baseline' not in manifest['documents'])]
    pending_queue=n.read(root/'review_requests.json') if (root/'review_requests.json').is_file() else {}
    issues=[c for c in cards if c['final_status'] not in GOOD]
    target=[c for c in cards if c['category'] in TARGET]
    return {'revision':revision(manifest,data),'scope':manifest['scope'],'items':cards,'issues':issues,
      'reviewed_and_resolved':[c['id'] for c in cards if c['reviewed'] and c['final_status'] in GOOD],
      'unresolved':[c['id'] for c in cards if c['final_status'] in UNRESOLVED],
      'incomplete_stages':incomplete,'model_recheck_pending':pending_queue.get('status')=='pending',
      'inspection_pass':bool(target) and all(c['final_status'] in GOOD for c in target) and not incomplete,
      'all_selected_checks_pass':bool(target) and not issues and not incomplete,
      'conclusion_scope':'inspection_pass仅指当前资料与实物及所选位置图核验；基线变化、未对应照片和缺失阶段另列，不能据此宣称全部检查通过',
      'can_export_final':not incomplete and not any(c['final_status'] in UNRESOLVED for c in cards) and pending_queue.get('status')!='pending',
      'baseline_provided':'baseline' in manifest['documents'],
      'interaction':'无需打开网页。可说：复查后全部合格，生成报告；或：除第3项保持待复核，其余我确认合格，生成当前判定报告。编号按元器件清单顺序，PCB/位置图须指明类别。'}

def deliver(args):
    import native_session as n
    root=Path(args.job).resolve();manifest=n.read(root/'manifest.json');data=n.read(root/'evidence.json')
    before=copy.deepcopy(data);current=summarize(root)
    if current['model_recheck_pending'] and not args.current_verdict:raise ValueError('仍有待执行的模型复查；先执行复查，或明确按当前判定导出')
    if args.confirm_all:
        if not args.user_instruction or not args.user_instruction.strip():raise ValueError('批量人工确认必须保存真实用户原话，不得由模型代填确认')
        if not args.revision or args.revision!=current['revision']:raise ValueError('批量确认对应的核验结果已改变；重新汇总后按用户真实指示处理')
        ids=set(args.exceptions or [])
        eligible={f['id']:f for f in data['findings'] if f['category'] in TARGET}
        if not ids<=set(eligible):raise ValueError('例外项必须是本次元器件、PCB或所选位置图的明确项目ID')
        stamp=datetime.now(timezone.utc).isoformat()
        for ident,f in eligible.items():
            if ident in ids:
                if args.exception_status:status=args.exception_status
                elif n.effective(f) in GOOD:status='uncertain'
                else:continue
                note='用户明确列为例外，未纳入其余项目合格确认；保留指定状态'
            else:
                if n.effective(f) in GOOD:continue
                status='recorded' if f['category']=='pcb' else 'pass'
                note='用户在对话中批量确认；原自动结论及模型复查记录保持不变'
            f.setdefault('history',[]).append({'previous_human':f.get('human'),'time':stamp})
            f['human']={'status':status,'note':note,'user_instruction':args.user_instruction,
              'evidence_fingerprint':n.finding_fingerprint(f),'time':stamp,'source':'conversation_batch_confirmation'}
        data.setdefault('conversation_history',[]).append({'instruction':args.user_instruction,'exceptions':sorted(ids),'time':stamp,'revision':args.revision})
    elif args.exceptions or args.exception_status:raise ValueError('例外项只能与真实用户的批量确认一起使用')
    n.validate(root,manifest,data)
    n.write(root/'evidence.json',data)
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            n.emit(SimpleNamespace(job=str(root),final=True,inspector=args.inspector,allow_unresolved=args.current_verdict))
    except Exception:
        n.write(root/'evidence.json',before)
        raise
    result=n.read(root/'final/summary.json');after=summarize(root)
    result['inspection_pass']=after['inspection_pass'];result['all_selected_checks_pass']=after['all_selected_checks_pass'];result['issues']=after['issues'];result['conclusion_scope']=after['conclusion_scope']
    result['reviewed_and_resolved']=after['reviewed_and_resolved'];result['interaction']='已保存到本机，无需打开网页或导入JSON'
    n.write(root/'final/conversation_summary.json',result)
    print(json.dumps(result,ensure_ascii=False))

def main():
    p=argparse.ArgumentParser(description=__doc__);p.add_argument('action',choices=['summary','deliver']);p.add_argument('--job',required=True)
    p.add_argument('--inspector',default=None);p.add_argument('--current-verdict',action='store_true')
    p.add_argument('--confirm-all',action='store_true');p.add_argument('--except',dest='exceptions',nargs='*',default=[])
    p.add_argument('--exception-status',choices=['different','uncertain','missing'])
    p.add_argument('--user-instruction');p.add_argument('--revision')
    args=p.parse_args()
    if args.action=='summary':print(json.dumps(summarize(args.job),ensure_ascii=False))
    else:deliver(args)

if __name__=='__main__':main()
