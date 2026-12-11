#!/usr/bin/env python3
"""Offline evidence workspace and report writer for the ACTIVE conversation model.
No model clients, credentials, network requests, or simulated recognition here.
The hosting agent must view the images and supply evidence.json itself.
"""
import argparse
from collections import Counter
from datetime import datetime, timezone
import difflib
import hashlib
import html
import json
import math
import os
from pathlib import Path
import re
import sys

HERE = Path(__file__).resolve().parent
# The sibling inspect.py entry point must not shadow Python's stdlib inspect.
sys.path[:] = [p for p in sys.path if Path(p or '.').resolve() != HERE]
import inspect as _stdlib_inspect
sys.path.insert(0,str(HERE))
STATUS = {'pass':'符合', 'different':'存在差异', 'uncertain':'待复查',
          'missing':'缺少资料', 'error':'执行失败', 'recorded':'PCB已记录',
          'unused':'未使用', 'not_run':'未执行'}
CATEGORIES = {'actual':'元器件', 'pcb':'PCB', 'baseline_text':'基线文字',
              'baseline_image':'基线图片', 'position':'位置图', 'unmatched':'未对应照片'}
GOOD = {'pass', 'recorded', 'unused'}
STAGE_LABELS={'baseline_text':'基线文字比较','baseline_images':'基线图片比较','mapping':'照片分类与对应','actual_parts':'元器件及PCB核验','automatic_review':'问题自动复查','position':'位置图比较'}
STAGE_STATES={'complete':'完成','partial':'部分完成','not_run':'未执行','not_selected':'未选择'}
STAGES = ('baseline_text', 'baseline_images', 'mapping', 'actual_parts', 'automatic_review', 'position')

def _norm_product(value):
    return re.sub(r'[^0-9a-z\u4e00-\u9fff]+','',str(value or '').lower())

def _pcb_inventory(snapshot, source_name, current_text):
    """Select one product's PCB rows and keep every board as an independent item."""
    reference=snapshot.get('pcb_reference',{})
    entries=reference.get('entries',[]) if reference.get('loaded',True) else []
    if not entries:return [],''
    haystack=_norm_product(str(source_name or '')+' '+str(current_text or '')[:12000])
    products=sorted({str(entry.get('product') or '') for entry in entries if entry.get('product')})
    scored=[]
    for product in products:
        token=_norm_product(product);score=1000 if token and token in haystack else 0
        for hint in re.findall(r'[a-z]*\d+[a-z0-9]*(?:方案)?',token):
            if len(hint)>=3 and hint in haystack:score+=len(hint)
        scored.append((score,product))
    scored.sort(reverse=True)
    if not scored or scored[0][0]<=0 or (len(scored)>1 and scored[0][0]==scored[1][0]):return [],''
    product=scored[0][1];selected=[entry for entry in entries if str(entry.get('product') or '')==product]
    rows=[]
    for index,entry in enumerate(selected,1):
        name=str(entry.get('pcb_name') or '').strip();version=str(entry.get('version') or '').strip()
        if not name and not version:continue
        rows.append({'id':f'PCB{index:03d}','kind':'pcb','no':str(entry.get('no') or index),'name':name,'model':'',
                     'reference_version':version,'fields':{'PCB板':name,'版本信息':version},'unused':False,
                     'source':f'PCB版本信息库：{product}：{entry.get("source_sheet") or product}：{entry.get("no") or index}'})
    return rows,product

def _grouped_output_dir(root,current_source,explicit=None,mode='final'):
    if explicit:return Path(explicit).expanduser().resolve()
    root=Path(root).resolve()
    if current_source:
        source_path=Path(current_source).resolve();stem=re.sub(r'[\\/:*?"<>|\x00-\x1f]','_',source_path.stem).strip(' .')[:80] or '本次任务'
        grouped=source_path.parent/(stem+'_核验结果')
        if root.name.startswith('_task') and (root.parent.resolve()==grouped.resolve() or grouped.resolve() in root.parents):
            return root.parent
        return grouped
    return root.parent if root.name.startswith('_task') else root/mode

def _fresh_task_root(requested):
    """Never mix a new run with evidence from an earlier conversation/run."""
    requested=Path(requested).expanduser().resolve()
    markers=('manifest.json','evidence.json','evidence.template.json','photo_sequence.json','validation_state.json')
    if not any((requested/name).exists() for name in markers):return requested
    stamp=datetime.now().astimezone().strftime('%Y%m%d-%H%M%S')
    for index in range(1,100):
        suffix='' if index==1 else f'-{index:02d}'
        candidate=requested.parent/(requested.name+'-'+stamp+suffix)
        if not candidate.exists():return candidate
    raise ValueError('无法创建独立任务目录；同秒运行数量过多')

def read(path):
    return json.loads(Path(path).read_text(encoding='utf-8-sig'))

def write(path, data):
    path=Path(path); path.parent.mkdir(parents=True,exist_ok=True)
    tmp=path.with_suffix('.tmp');tmp.write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding='utf-8');tmp.replace(path)

def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()

def prepare(args):
    requested_root=Path(args.out).expanduser().resolve()
    root=_fresh_task_root(requested_root)
    assets=root/'_assets';assets.mkdir(parents=True,exist_ok=True)
    from template_manager import inspect_templates
    use_pcb=not bool(getattr(args,'no_pcb_reference',False))
    template_snapshot=inspect_templates(getattr(args,'home',None),getattr(args,'config',None),
                                        getattr(args,'report_template',None),getattr(args,'pcb_reference',None),use_pcb)
    write(root/'template_snapshot.json',template_snapshot)
    os.environ['DATA_DIR']=str(root/'_engine')
    sys.path.insert(0,str(HERE/'runtime'))
    import inspection_engine as engine
    from inspect_cli import unpack_document
    docs={}; images=[]
    for role,value,prefix in [('baseline',args.baseline,'B'),('current',args.reference,'A'),('actual',args.photos,'P')]:
        if not value:continue
        path=Path(value).expanduser().resolve()
        if path.is_dir():
            if role!='actual':raise ValueError('基线和当前清单应提供文档文件')
            from photo_order import unpack_directory
            doc=unpack_directory(engine,path,assets,getattr(args,'order',None))
        else:
            if path.stat().st_size>200*1024**2:raise ValueError('输入超过200MiB预算，未截断')
            doc=unpack_document(engine,path.read_bytes(),path.name,assets)
        text_file=root/(role+'.txt');text_file.write_text(doc['text'],encoding='utf-8')
        docs[role]={'source':str(path),'sha256':doc.get('sha256') or sha(path),'text_file':text_file.name,'warnings':doc['warnings']}
        for key in ('is_directory','source_entries','photo_order'):
            if key in doc:docs[role][key]=doc[key]
        if role=='actual' and not path.is_dir():
            docs[role]['photo_order']={'source':'archive_or_document_entry_order','warnings':[]}
        if role=='actual' and path.is_dir():
            order_snapshot={'version':1,'source':doc.get('photo_order',{}).get('source'),'root':str(path),
                            'files':doc.get('source_entries',[]),'content_fingerprint':doc.get('sha256')}
            write(root/'photo_order.snapshot.json',order_snapshot)
        for i,img in enumerate(doc['images'],1):
            images.append({'id':f'{prefix}{i:03d}','document':role,'name':img['name'],
                           'path':str(Path(img['path']).relative_to(root)), 'sha256':sha(img['path']),'input_index':i})
    if not any(i['document']=='actual' for i in images):raise ValueError('没有可读实物图片')
    diff=None
    if 'baseline' in docs:
        diff='\n'.join(difflib.unified_diff((root/'baseline.txt').read_text(encoding='utf-8').splitlines(),(root/'current.txt').read_text(encoding='utf-8').splitlines(),fromfile='基线',tofile='当前',lineterm=''))
        (root/'baseline_diff.txt').write_text(diff,encoding='utf-8')
    current_source=docs.get('current',{}).get('source','')
    current_text=(root/'current.txt').read_text(encoding='utf-8') if (root/'current.txt').is_file() else ''
    pcb_inventory,pcb_product=_pcb_inventory(template_snapshot,current_source,current_text)
    manifest={'version':3,'mode':'active_conversation','scope':args.scope,'created':datetime.now(timezone.utc).isoformat(),
              'run_id':root.parent.name if root.name.startswith('_task') else root.name,
              'requested_task_root':str(requested_root),
              'documents':docs,'images':images,'baseline_text_changed':None if diff is None else bool(diff)}
    manifest['pcb_inventory']=pcb_inventory;manifest['pcb_product']=pcb_product
    manifest['templates']={
        'report':{k:template_snapshot['report'][k] for k in ('path','sha256','size','mtime_ns','layout')},
        'pcb_reference':({k:template_snapshot['pcb_reference'][k] for k in ('path','sha256','size','mtime_ns','source_mode','entry_count','decision_boundary')}
                         if template_snapshot['pcb_reference'].get('loaded',True) else template_snapshot['pcb_reference']),
        'snapshot_file':'template_snapshot.json'
    }
    manifest['fingerprint']=hashlib.sha256(json.dumps(manifest,sort_keys=True).encode()).hexdigest()
    write(root/'manifest.json',manifest)
    read_skeleton=[{'image_id':image['id'],'image_sha256':image['sha256'],'input_index':image.get('input_index'),
                    'role':'unknown','observed':''} for image in images]
    template={'manifest_fingerprint':manifest['fingerprint'],'execution':{'mode':'active_conversation_model','model':'当前会话模型（具体名称未公开）'},
              'scope':args.scope,'stages':{s:{'status':'not_run','reason':''} for s in STAGES},
              'inventory':pcb_inventory, 'image_reads':read_skeleton, 'findings':[], 'warnings':([] if pcb_inventory else ['未能唯一匹配PCB产品工作表，须在对话中明确产品后逐板补入，禁止合并成一行'])}
    write(root/'evidence.template.json',template)
    print(json.dumps({'job':str(root),'manifest':str(root/'manifest.json'),'template':str(root/'evidence.template.json'),
                      'images':len(images),'next':'由当前会话模型实际看图，按native-session.md保存evidence.json；无需配置接口'},ensure_ascii=False))

def finding_fingerprint(f):
    return hashlib.sha256(json.dumps({k:v for k,v in f.items() if k not in ('human','history')},sort_keys=True,ensure_ascii=False).encode()).hexdigest()

def _visible_component_identity(row,visible,finding=None):
    """Require a visible expected model/approved marking before automatic pass."""
    finding=finding or {};name=str(row.get('name','')).strip()
    if name in ('片式电阻','片式电容') and finding.get('shared_photo_basis'):
        return bool(str(visible or '').strip())
    fields=row.get('fields',{}) if isinstance(row.get('fields'),dict) else {}
    candidates=[row.get('model',''),fields.get('型号','')]+list(row.get('approved_markings',[]) or [])
    visible_norm=re.sub(r'[^0-9a-z]+','',str(visible or '').lower())
    for value in candidates:
        value=str(value or '')
        full=re.sub(r'[^0-9a-z]+','',value.lower())
        if len(full)>=3 and full in visible_norm:return True
        for token in re.findall(r'[a-z]*\d+[a-z0-9]*',value.lower()):
            token=re.sub(r'[^0-9a-z]+','',token)
            if len(token)>=3 and token in visible_norm:return True
    return False

def _unique_identity_targets(inventory,visible,kind=None):
    """Return rows uniquely supported by literal identity text in one first read."""
    targets=[];clean=lambda value:re.sub(r'[^0-9a-z]+','',str(value or '').lower())
    for row in inventory:
        if row.get('unused') or (kind and row.get('kind')!=kind):continue
        if row.get('kind')=='component' and _visible_component_identity(row,visible):targets.append(row.get('id'))
        elif row.get('kind')=='pcb':
            version=row.get('reference_version') or row.get('fields',{}).get('版本信息','')
            if len(clean(version))>=4 and clean(version) in clean(visible):targets.append(row.get('id'))
    return [target for target in targets if target]

def effective(f):
    return f.get('human',{}).get('status') or f['status']

def preflight_issues(root,manifest,data):
    """Return all common evidence problems together so repairs do not loop one-by-one."""
    issues=[]
    actual_doc=manifest.get('documents',{}).get('actual',{})
    if actual_doc.get('is_directory') and actual_doc.get('photo_order',{}).get('source') not in ('explorer_view','explicit_order_manifest'):
        issues.append('照片文件夹没有可证明的资源管理器视图顺序或显式顺序清单，禁止导出')
    images={i.get('id'):i for i in manifest.get('images',[]) if i.get('id')}
    inventory=data.get('inventory',[]);row_ids=[r.get('id') for r in inventory if r.get('id')]
    findings=data.get('findings',[])
    readmap={r.get('image_id'):r for r in data.get('image_reads',[]) if r.get('image_id')}
    read_ids=[r.get('image_id') for r in data.get('image_reads',[]) if r.get('image_id')]
    duplicate_reads=sorted({value for value in read_ids if read_ids.count(value)>1})
    if duplicate_reads:issues.append('同一照片存在重复首读记录：'+'、'.join(duplicate_reads))
    for image_id,read_item in readmap.items():
        image=images.get(image_id,{})
        if image.get('sha256') and read_item.get('image_sha256')!=image.get('sha256'):
            issues.append(f'{image_id}首读记录的图片SHA256与manifest不一致，疑似识读内容串图')
        observed=read_item.get('observed')
        if image.get('document')=='actual' and not str(observed or '').strip():
            issues.append(f'{image_id}实物照片尚未完成单图首读')
    initial_map={p.get('item_id'):p.get('photo_id') for p in data.get('initial_pairs',[]) if p.get('item_id')}
    invmap={r.get('id'):r for r in inventory};seen_primary={};seen_hash={};linked=[]
    def shared_passive(a,b):
        names={str(invmap.get(a.get('item_id'),{}).get('name','')).strip(),str(invmap.get(b.get('item_id'),{}).get('name','')).strip()}
        return names<={'片式电阻','片式电容'} and bool(a.get('shared_photo_basis')) and bool(b.get('shared_photo_basis'))
    for f in findings:
        ident=f.get('id') or '<无ID>';category=f.get('category')
        if category not in ('actual','pcb'):continue
        item_id=f.get('item_id');linked.append(item_id)
        if item_id not in row_ids:issues.append(f'{ident}未对应有效清单行')
        primary=f.get('primary_image_id')
        if not primary:issues.append(f'{ident}缺少primary_image_id')
        elif primary not in images:issues.append(f'{ident}主图{primary}不存在')
        elif images[primary].get('document')!='actual':issues.append(f'{ident}主图{primary}不是实物照片')
        else:
            if primary in seen_primary and not shared_passive(seen_primary[primary],f):issues.append(f'主图{primary}被非片式电阻/电容项目重复占用')
            seen_primary[primary]=f
            digest=images[primary].get('sha256')
            if digest:
                if digest in seen_hash and not shared_passive(seen_hash[digest],f):issues.append(f'内容相同照片被非片式电阻/电容项目重复占用')
                seen_hash[digest]=f
        identity=f.get('identity_check',{})
        if identity.get('result') not in ('match','mismatch','uncertain') or not str(identity.get('basis','')).strip():
            issues.append(f'{ident}缺少完整identity_check')
        elif f.get('status') in ('pass','different','recorded') and identity['result']!='match':
            issues.append(f'{ident}照片身份未确认却给出确定结论')
        if f.get('status') in ('pass','different','recorded') and not f.get('observed'):
            issues.append(f'{ident}确定结论缺少实际所见')
        evidence=f.get('evidence',[])
        primary_evidence=[ev for ev in evidence if ev.get('image_id')==primary and str(ev.get('quote','')).strip()]
        if f.get('status') in ('pass','different','recorded'):
            if not primary_evidence:
                issues.append(f'{ident}确定结论缺少本次主图逐字证据')
            elif any(not str(ev.get('region','')).strip() for ev in primary_evidence):
                issues.append(f'{ident}本次主图证据缺少可定位区域')
            first_read=readmap.get(primary,{})
            first_observed=first_read.get('observed',first_read.get('text',first_read.get('quote','')))
            first_text=json.dumps(first_observed,ensure_ascii=False) if isinstance(first_observed,(dict,list)) else str(first_observed or '')
            normalize=lambda value:re.sub(r'[^0-9a-z\u4e00-\u9fff]+','',str(value or '').lower())
            read_norm=normalize(first_text)
            if primary_evidence and (not read_norm or not all(normalize(ev.get('quote')) in read_norm for ev in primary_evidence)):
                issues.append(f'{ident}结论证据不在同一照片的首次识读记录中，疑似借用了其他图片信息')
        if primary and initial_map.get(item_id) not in (None,'',primary):
            if not str(f.get('correction_reason','')).strip():
                issues.append(f'{ident}改变了初始照片对应但没有错序复查依据')
            visible=' '.join(str(ev.get('quote','')) for ev in primary_evidence)
            if category=='actual' and not _visible_component_identity(invmap.get(item_id,{}),visible,f):
                issues.append(f'{ident}改配后的主图没有目标行型号或认可丝印，不允许换位')
        review=f.get('review',{}) if isinstance(f.get('review',{}),dict) else {}
        if review.get('performed'):
            attempts=int(review.get('attempts',1) or 1)
            source_image=review.get('source_image_id') or primary
            first=readmap.get(source_image,{})
            first_observed=first.get('observed',first.get('text',first.get('quote','')))
            first_text=json.dumps(first_observed,ensure_ascii=False) if isinstance(first_observed,(dict,list)) else str(first_observed or '')
            targets=_unique_identity_targets(inventory,first_text,invmap.get(item_id,{}).get('kind'))
            if attempts>1:issues.append(f'{ident}同一照片复查超过一次')
            if initial_map.get(item_id) in (None,'',primary):issues.append(f'{ident}未改变照片对应却执行了自动复查；模糊或证据不足应首读后直接待复核')
            if targets!=[item_id]:issues.append(f'{ident}自动复查没有由同图首读中的唯一明确身份支持，禁止因模糊反复复查')
        if category=='actual' and f.get('status')=='pass':
            visible=' '.join(str(ev.get('quote','')) for ev in evidence if ev.get('image_id')==primary)
            if not _visible_component_identity(invmap.get(item_id,{}),visible,f):issues.append(f'{ident}本次主图未出现清单型号或认可丝印，不能自动判合格')
        if category=='pcb' and f.get('status')=='recorded':
            actual=f.get('actual_version')
            if not actual and isinstance(f.get('observed'),dict):actual=f['observed'].get('version','')
            if not actual and isinstance(f.get('observed'),str):actual=f.get('observed','')
            visible=' '.join(str(ev.get('quote','')) for ev in evidence if ev.get('image_id')==primary)
            clean=lambda value:re.sub(r'[^0-9a-z]+','',str(value or '').lower())
            if not clean(actual) or clean(actual) not in clean(visible):issues.append(f'{ident}实际版本未被本次主图逐字支持')
            if any(word in str(f.get('reason',''))+' '+visible for word in ('遮挡','未读清','无法辨认','无法完整','不完整','模糊不可辨')):issues.append(f'{ident}丝印不完整却记录了完整PCB版本')
    assigned={f.get('primary_image_id'):f.get('item_id') for f in findings if f.get('category') in ('actual','pcb') and f.get('primary_image_id')}
    initial_kind={p.get('photo_id'):invmap.get(p.get('item_id'),{}).get('kind') for p in data.get('initial_pairs',[]) if p.get('photo_id')}
    for image_id,read_item in readmap.items():
        if images.get(image_id,{}).get('document')!='actual':continue
        observed=read_item.get('observed',read_item.get('text',read_item.get('quote','')))
        visible=json.dumps(observed,ensure_ascii=False) if isinstance(observed,(dict,list)) else str(observed or '')
        targets=_unique_identity_targets(inventory,visible,initial_kind.get(image_id))
        if len(targets)==1 and assigned.get(image_id)!=targets[0]:
            issues.append(f'照片{image_id}首次识读已清晰唯一对应{targets[0]}，但仍分配给{assigned.get(image_id) or "无"}；必须执行一次错序改配')
    duplicates=sorted({value for value in linked if value and linked.count(value)>1})
    if duplicates:issues.append('清单行重复计数：'+'、'.join(duplicates))
    if manifest.get('scope')!='position':
        missing=sorted(set(row_ids)-set(linked));extra=sorted(set(linked)-set(row_ids))
        if missing:issues.append('清单行尚未覆盖：'+'、'.join(missing))
        if extra:issues.append('存在额外清单行引用：'+'、'.join(extra))
    expected_pcb={r.get('id') for r in manifest.get('pcb_inventory',[]) if r.get('id')}
    actual_pcb={r.get('id') for r in inventory if r.get('kind')=='pcb'}
    if expected_pcb-actual_pcb:issues.append('PCB版本库项目被遗漏或合并：'+'、'.join(sorted(expected_pcb-actual_pcb)))
    read_ids={r.get('image_id') for r in data.get('image_reads',[])}
    if data.get('stages',{}).get('mapping',{}).get('status')=='complete':
        unread=sorted(i for i,v in images.items() if v.get('document')=='actual' and i not in read_ids)
        if unread:issues.append('实物图片尚未分类识读：'+'、'.join(unread))
    return list(dict.fromkeys(issues))

def check(args):
    root=Path(args.job).expanduser().resolve();manifest=read(root/'manifest.json');data=read(root/'evidence.json')
    issues=preflight_issues(root,manifest,data);fingerprint=hashlib.sha256(json.dumps(issues,ensure_ascii=False).encode()).hexdigest()
    state_path=root/'validation_state.json';state=read(state_path) if state_path.is_file() else {'history':[]}
    history=state.setdefault('history',[]);same_as_previous=bool(history and history[-1].get('fingerprint')==fingerprint)
    history.append({'time':datetime.now(timezone.utc).isoformat(),'fingerprint':fingerprint,'issue_count':len(issues)})
    state['history']=history[-6:];state['halted']=bool(issues and (same_as_previous or len(history)>=3));state['issues']=issues
    write(state_path,state)
    result={'ok':not issues,'issue_count':len(issues),'issues':issues,'halted':state['halted'],
            'message':'一次修复全部问题后再校验' if issues and not state['halted'] else '问题没有减少，停止自动修复并在对话中说明' if state['halted'] else '证据预检通过'}
    print(json.dumps(result,ensure_ascii=False));return 2 if issues else 0

def validate(root, manifest, data):
    if data.get('manifest_fingerprint')!=manifest['fingerprint']:raise ValueError('证据对应的输入指纹不符')
    if data.get('scope')!=manifest['scope']:raise ValueError('范围与任务不符')
    if data.get('execution',{}).get('mode')!='active_conversation_model':raise ValueError('应如实记录当前会话模型执行方式')
    for role,doc in manifest['documents'].items():
        if doc.get('is_directory'):
            from photo_order import fingerprint
            if fingerprint(doc['source'],doc['source_entries'])!=doc['sha256']:raise ValueError('输入目录已改变：'+role)
        elif not Path(doc['source']).is_file() or sha(doc['source'])!=doc['sha256']:raise ValueError('输入已改变或缺失：'+role)
    images={i['id']:i for i in manifest['images']}
    for i in images.values():
        if sha(root/i['path'])!=i['sha256']:raise ValueError('图片内容已改变：'+i['id'])
    if set(data.get('stages',{}))!=set(STAGES):raise ValueError('六个流程阶段都必须记录')
    for name,s in data['stages'].items():
        if s.get('status') not in ('complete','partial','not_run','not_selected'):raise ValueError('无效阶段状态：'+name)
        if s['status']!='complete' and not s.get('reason'):raise ValueError('未完成阶段必须说明原因：'+name)
    if 'baseline' not in manifest['documents'] and any(data['stages'][s]['status'] not in ('not_run','partial') for s in ('baseline_text','baseline_images')):
        raise ValueError('缺基线时不能声明基线阶段完成或未选择')
    if manifest['scope']=='parts' and data['stages']['position']['status']!='not_selected':raise ValueError('未选择位置图不能执行位置图核验')
    if manifest['scope']=='position' and data['stages']['actual_parts']['status']!='not_selected':raise ValueError('仅位置图模式不执行元器件核验')
    for s in ('baseline_text','baseline_images','mapping','automatic_review'):
        if data['stages'][s]['status']=='not_selected':raise ValueError('必需阶段不能跳过：'+s)
    reads=data.get('image_reads',[]);read_ids=[r.get('image_id') for r in reads]
    if len(read_ids)!=len(set(read_ids)) or any(i not in images for i in read_ids):raise ValueError('图片识读编号无效或重复')
    for r in reads:
        if r.get('role') not in ('component','pcb','position','document','unknown'):raise ValueError('图片必须有明确分类或unknown')
        if not isinstance(r.get('observed'),str) or not r['observed'].strip():raise ValueError('逐图记录可见内容或具体不可读原因')
    inventory=data.get('inventory',[]);row_ids=[r.get('id') for r in inventory]
    if len(row_ids)!=len(set(row_ids)) or any(not r for r in row_ids):raise ValueError('清单项目编号为空或重复')
    for r in inventory:
        if r.get('kind') not in ('component','pcb') or not r.get('source'):raise ValueError('清单项目须有类别与原文定位')
        if r.get('unused') and not r.get('unused_basis'):raise ValueError('未使用必须有清单注明或原表注释的明确依据，不能仅凭/推断')
    findings=data.get('findings',[]);ids=[f.get('id') for f in findings]
    if len(ids)!=len(set(ids)) or any(not x for x in ids):raise ValueError('核验项目编号为空或重复')
    invmap={r.get('id'):r for r in inventory};linked=[];primary_used={};primary_hashes={}
    def shared_passive(a,b):
        names={str(invmap.get(a.get('item_id'),{}).get('name','')).strip(),str(invmap.get(b.get('item_id'),{}).get('name','')).strip()}
        return names<={'片式电阻','片式电容'} and bool(a.get('shared_photo_basis')) and bool(b.get('shared_photo_basis'))
    for f in findings:
        cat=f.get('category')
        if cat not in CATEGORIES or f.get('status') not in STATUS:raise ValueError('无效类别或判定')
        if not f.get('reason'):raise ValueError('项目缺少判定依据：'+f['id'])
        if cat=='position' and manifest['scope']=='parts':raise ValueError('未选择位置图不得混入位置图结论')
        if cat in ('actual','pcb'):
            linked.append(f.get('item_id'))
            if f.get('item_id') not in row_ids:raise ValueError('实物项目未对应清单行')
        evidence=f.get('evidence',[])
        for ev in evidence:
            if ev.get('image_id') not in images or not ev.get('quote'):raise ValueError('图像证据须有有效图片编号和实际所见')
        if cat in ('actual','pcb') and evidence:
            primary=f.get('primary_image_id')
            if not primary or primary not in images or images[primary]['document']!='actual':raise ValueError('实物项目缺少有效主图：'+f['id'])
            if primary in primary_used and not shared_passive(primary_used[primary],f):raise ValueError('同一主图只能由片式电阻/片式电容在明确说明后共用：'+primary)
            primary_used[primary]=f
            digest=images[primary]['sha256']
            if digest in primary_hashes and not shared_passive(primary_hashes[digest],f):raise ValueError('内容相同照片只能由片式电阻/片式电容在明确说明后共用')
            primary_hashes[digest]=f
        if cat in ('actual','pcb'):
            mapping=f.get('identity_check',{})
            if mapping.get('result') not in ('match','mismatch','uncertain') or not mapping.get('basis'):
                raise ValueError('项目缺少照片与清单行的身份核对：'+f['id'])
            if f['status'] in ('pass','different','recorded') and mapping['result']!='match':
                raise ValueError('照片身份未确认时不能给确定结论：'+f['id'])
            if f['status'] in ('pass','different','recorded') and not f.get('observed'):
                raise ValueError('确定结论缺少实物实际所见：'+f['id'])
            if cat=='actual' and f.get('status')=='pass':
                visible=' '.join(str(ev.get('quote','')) for ev in evidence if ev.get('image_id')==f.get('primary_image_id'))
                if not _visible_component_identity(invmap.get(f.get('item_id'),{}),visible,f):
                    raise ValueError('本次主图未出现清单型号或认可丝印，不能自动判合格：'+f['id'])
        if cat in ('actual','pcb','position','baseline_image') and f['status'] in {'pass','recorded','different'} and not evidence:
            raise ValueError('确定的图像结论缺少图片证据：'+f['id'])
        if cat in ('position','baseline_image') and f['status'] in ('pass','different'):
            docs={images[ev['image_id']]['document'] for ev in evidence}
            needed={'baseline','current'} if cat=='baseline_image' else {'current','actual'}
            if not needed<=docs:raise ValueError('双图比较缺少两侧证据：'+f['id'])
        human=f.get('human')
        if human and human.get('evidence_fingerprint')!=finding_fingerprint(f):raise ValueError('自动证据已改变，原人工判定过期：'+f['id'])
        if human and (human.get('status') not in STATUS or not human.get('note') or not human.get('user_instruction')):
            raise ValueError('人工判定缺少用户原话及依据')
        if f.get('correction_reason') and data['stages']['automatic_review']['status']=='complete':
            review=f.get('review',{})
            if review.get('performed') is not True or not review.get('method') or not review.get('observation'):
                raise ValueError('错序调整缺少实际复查方法或所见：'+f['id'])
            if 'evidence' not in review and not evidence:raise ValueError('问题复查缺少证据记录：'+f['id'])
    if len(linked)!=len(set(linked)):raise ValueError('同一清单行被重复计数')
    if manifest['scope']!='position' and set(linked)!=set(row_ids):raise ValueError('清单未全部覆盖或存在额外行')
    expected_pcb={r.get('id') for r in manifest.get('pcb_inventory',[]) if r.get('id')}
    if not expected_pcb<={r.get('id') for r in inventory if r.get('kind')=='pcb'}:raise ValueError('PCB项目被遗漏或合并，必须每块板独立一行')
    if data['stages']['mapping']['status']=='complete' and not {i for i in images if images[i]['document']=='actual'}<=set(read_ids):
        raise ValueError('实物图片没有全部分类识读')
    if data['stages']['baseline_images']['status']=='complete' and not {i for i in images if images[i]['document'] in ('baseline','current')}<=set(read_ids):
        raise ValueError('资料图片没有全部覆盖')
    if data['stages']['actual_parts']['status']=='complete' and manifest['scope']!='position' and not inventory:
        raise ValueError('不能把空清单标记完成')
    if data['stages']['position']['status']=='complete' and not any(f['category']=='position' for f in findings):raise ValueError('位置图阶段没有成对比较结果')
    if data['stages']['baseline_text']['status']=='complete' and not any(f['category']=='baseline_text' for f in findings):raise ValueError('缺少基线全量文字比较结论')
    if data['stages']['baseline_images']['status']=='complete' and any(i['document'] in ('baseline','current') for i in images.values()) and not any(f['category']=='baseline_image' for f in findings):raise ValueError('缺少基线图像比较结论')
    if data['stages']['baseline_images']['status']=='complete':
        covered={ev['image_id'] for f in findings if f['category']=='baseline_image' for ev in f.get('evidence',[])}
        required={i['id'] for i in images.values() if i['document'] in ('baseline','current')}
        if not required<=covered:raise ValueError('基线或当前资料图片未全部比较或记录未配对情况')
    if data['stages']['position']['status']=='complete':
        positions={r['image_id'] for r in reads if r['role']=='position'}
        reference_positions={pid for pid in positions if images[pid]['document']=='current'}
        actual_positions={pid for pid in positions if images[pid]['document']=='actual'}
        covered={ev['image_id'] for f in findings if f['category']=='position' for ev in f.get('evidence',[])}
        if not reference_positions or not (reference_positions|actual_positions)<=covered:
            raise ValueError('所选位置图未全部比较或记录未配对情况')
    from photo_order import sequence_pairs
    initial={p['item_id']:p['photo_id'] for p in data.get('initial_pairs',sequence_pairs(inventory,reads,manifest['images'],data.get('shared_photo_confirmations')))}
    for f in findings:
        if f['category'] not in ('actual','pcb') or not f.get('evidence'):continue
        main=f.get('primary_image_id') or next((ev['image_id'] for ev in f['evidence'] if images[ev['image_id']]['document']=='actual'),None)
        if main and initial.get(f['item_id']) not in ('',None,main) and not f.get('correction_reason'):
            raise ValueError('对应与初始图片顺序不同，须记录错序复查依据：'+f['id'])
        if f['category']=='pcb' and f.get('status')=='recorded':
            actual=f.get('actual_version')
            if not actual and isinstance(f.get('observed'),dict):actual=f['observed'].get('version','')
            if not actual and isinstance(f.get('observed'),str):actual=f.get('observed','')
            visible=' '.join(str(ev.get('quote','')) for ev in f.get('evidence',[]) if ev.get('image_id')==main)
            clean=lambda value:re.sub(r'[^0-9a-z]+','',str(value or '').lower())
            if not clean(actual) or clean(actual) not in clean(visible):
                raise ValueError('PCB实际版本没有被本次主图证据逐字支持，不能从版本库或历史报告补全：'+f['id'])
            if any(word in str(f.get('reason',''))+' '+visible for word in ('遮挡','未读清','无法辨认','无法完整','不完整','模糊不可辨')):
                raise ValueError('PCB丝印存在遮挡或未读清时只能待复核，不能记录完整版本：'+f['id'])
    return images

def text(value):
    return json.dumps(value,ensure_ascii=False) if isinstance(value,(dict,list)) else str(value or '')

def fields_text(value):
    if isinstance(value,dict):return '\n'.join(str(k)+'：'+text(v) for k,v in value.items())
    return text(value)

def label(f,status):
    return '不符合' if status=='different' and f.get('category')=='actual' else STATUS[status]

def safe(value):
    if isinstance(value,(int,float,bool)):return value
    value=text(value)
    return "'"+value if value.startswith(('=','+','-','@')) else value

def sheet(wb,name,headers,rows,widths,row_starts=None):
    from openpyxl.styles import Alignment,Font,PatternFill
    from openpyxl.utils import get_column_letter
    ws=wb.create_sheet(name);ws.append(headers)
    # Continue long evidence on additional physical rows; do not shrink text or clip.
    def chunks(value,width):
        if isinstance(value,(int,float,bool)):return [value]
        cap=max(40,int((width-2)*9));parts=[];part='';units=0
        for ch in text(value):
            cost=max(1,int(width-2)) if ch=='\n' else (2 if ord(ch)>255 else 1)
            if units+cost>cap and part:parts.append(part);part='';units=0
            part+=ch;units+=cost
        parts.append(part)
        return parts
    for row in rows:
        if row_starts is not None:row_starts.append(ws.max_row+1)
        split=[chunks(v,widths[i]) for i,v in enumerate(row)]
        for j in range(max(map(len,split),default=1)):
            values=[v[j] if j<len(v) else '' for v in split]
            if j and not values[0]:values[0]=str(row[0])+'（续'+str(j+1)+'）'
            ws.append([safe(v) for v in values])
    for i,width in enumerate(widths,1):ws.column_dimensions[get_column_letter(i)].width=width
    ws.freeze_panes='C2';ws.auto_filter.ref=ws.dimensions
    for c in ws[1]:c.font=Font(name='宋体',bold=True,color='000000');c.fill=PatternFill('solid',fgColor='E7E6E6');c.alignment=Alignment(wrap_text=True,vertical='center')
    ws.row_dimensions[1].height=32
    for row in ws.iter_rows(min_row=2):
        lines=1
        for i,c in enumerate(row):
            c.font=Font(name='宋体',size=11,color='000000');c.alignment=Alignment(wrap_text=True,vertical='top')
            lines=max(lines,sum(max(1,math.ceil(sum(2 if ord(ch)>255 else 1 for ch in line)/max(1,widths[i]-2))) for line in text(c.value).split('\n')))
        ws.row_dimensions[row[0].row].height=min(400,max(32,lines*16+8))
    ws.sheet_properties.pageSetUpPr.fitToPage=True;ws.page_setup.orientation='landscape';ws.page_setup.paperSize=ws.PAPERSIZE_A3;ws.page_setup.fitToWidth=1;ws.page_setup.fitToHeight=0
    ws.print_title_rows='1:1';ws.print_options.horizontalCentered=True;ws.print_area=ws.dimensions
    return ws

def emit(args):
    import openpyxl
    root=Path(args.job).resolve();manifest=read(root/'manifest.json');data=read(root/'evidence.json')
    issues=preflight_issues(root,manifest,data)
    if issues:raise ValueError('证据预检发现'+str(len(issues))+'项问题，请一次处理完毕：\n- '+'\n- '.join(issues))
    images=validate(root,manifest,data)
    fs=data['findings'];inv={r['id']:r for r in data['inventory']}
    unresolved=[f for f in fs if effective(f) in ('uncertain','missing','error','not_run')]
    incomplete=[s for s,v in data['stages'].items() if v['status'] not in ('complete','not_selected') and not (s in ('baseline_text','baseline_images') and 'baseline' not in manifest['documents'])]
    allow_current=bool(getattr(args,'allow_unresolved',False))
    inspector=getattr(args,'inspector',None)
    if inspector is None:inspector=data.get('delivery',{}).get('inspector','')
    state=('最终报告（按当前判定导出，未进行二次审核'+('，含未决或未执行项' if unresolved or incomplete else '')+'）' if args.final and allow_current else '草稿待复查' if unresolved or incomplete else '最终检验报告' if args.final else '待审核草稿')
    if args.final and (unresolved or incomplete) and not allow_current:
        emit(argparse.Namespace(job=str(root),final=False,inspector=inspector))
        raise ValueError('仍有待复查项目或未完成阶段，已更新草稿；请复查后导出正式报告')
    mode='final' if args.final else 'draft'
    current_source=manifest.get('documents',{}).get('current',{}).get('source','')
    out=_grouped_output_dir(root,current_source,getattr(args,'output',None),mode)
    out.mkdir(parents=True,exist_ok=True)
    summary=Counter(effective(f) for f in fs if f['category']=='actual')
    category_summary={category:dict(Counter(effective(f) for f in fs if f['category']==category)) for category in CATEGORIES}
    actual_doc=manifest.get('documents',{}).get('actual',{})
    order_source=actual_doc.get('photo_order',{}).get('source','archive_or_document_entry_order')
    meta=[['执行状态',state],['运行ID',manifest.get('run_id',root.name)],['照片顺序来源',order_source],['照片内容指纹',actual_doc.get('sha256','')],['识别方式','当前对话模型识别'],['使用模型',data['execution'].get('model','当前会话模型（名称未公开）')],['元器件总项数',sum(summary.values())]]+[['不符合' if k=='different' else STATUS[k],v] for k,v in sorted(summary.items())]+[['待复查项',len(unresolved)],['未完成阶段','、'.join(STAGE_LABELS[s] for s in incomplete)],['输入指纹',manifest['fingerprint']]]
    meta.extend([[STAGE_LABELS[s],STAGE_STATES[v['status']]+' '+v.get('reason','')] for s,v in data['stages'].items()])
    for category,counts in category_summary.items():
        if category=='actual':continue
        meta.append([CATEGORIES[category]+'总项数',sum(counts.values())])
        meta.extend([[CATEGORIES[category]+'：'+STATUS[status],count] for status,count in counts.items()])
    meta.extend([['资料警告',w] for doc in manifest['documents'].values() for w in doc.get('warnings',[])])
    meta.extend([['核验警告',w] for w in data.get('warnings',[])])
    headers=['项目ID','名称','原清单所有字段','期望型号/认可丝印','实际观察','自动判定','自动复查','人工判定','最终判定','依据与覆盖范围','照片证据']
    def report_row(f):
        r=inv.get(f.get('item_id'),{});ev='\n'.join(e['image_id']+' '+images[e['image_id']]['name']+'：'+e['quote'] for e in f.get('evidence',[]))
        review=f.get('review',{});human=f.get('human',{})
        review_text='未触发专项复查' if not review.get('performed') else '\n'.join(text(review.get(k,'')) for k in ('method','observation','evidence') if review.get(k))
        human_text='未人工改判' if not human else label(f,human['status'])+'：'+human['note']+'\n用户意见：'+human['user_instruction']
        expected=f.get('expected') or r.get('model') or r.get('fields',{}).get('型号','')
        observed=f.get('observed') or '\n'.join(e['quote'] for e in f.get('evidence',[]))
        return [f['id'],r.get('name',f.get('title','')),fields_text(r.get('fields',{})),expected,observed,label(f,f['status']),review_text,human_text,label(f,effective(f)),f['reason'],ev]
    widths=[12,20,40,28,40,12,36,30,12,50,45]
    for filename,main in [('主要元器件清单检验报告.xlsx',True),('差异报告.xlsx',False)]:
        wb=openpyxl.Workbook();wb.remove(wb.active)
        sheet(wb,'核验概览',['项目','值'],meta,[24,110])
        if main:
            sheet(wb,'主要元器件清单检验报告',headers,[report_row(f) for f in fs if f['category']=='actual'],widths)
            sheet(wb,'PCB板号记录',headers,[report_row(f) for f in fs if f['category']=='pcb'],widths)
        else:
            sheet(wb,'差异与待复查',headers,[report_row(f) for f in fs if effective(f) not in GOOD],widths)
            sheet(wb,'基线文字及图像',headers,[report_row(f) for f in fs if f['category'].startswith('baseline')],widths)
        if manifest['scope']!='parts':sheet(wb,'位置图比较',headers,[report_row(f) for f in fs if f['category']=='position'],widths)
        row_starts=[]
        ws=sheet(wb,'原图证据',['图片ID','角色','文件名','可见内容','原图链接'],[[r['image_id'],r['role'],images[r['image_id']]['name'],r['observed'],'查看原图'] for r in data['image_reads']],[12,15,42,90,18],row_starts=row_starts)
        for n,r in zip(row_starts,data['image_reads']):ws.cell(n,5).hyperlink='../'+images[r['image_id']]['path']
        if not main:wb.save(out/filename)
    from report_delivery import write_template_report,report_filename,native_items
    from template_manager import inspect_report_template
    recorded_template=manifest.get('templates',{}).get('report',{})
    template_value=getattr(args,'template',None) or recorded_template.get('path')
    live_template=inspect_report_template(template_value)
    if recorded_template and live_template['sha256'] != recorded_template.get('sha256'):
        data.setdefault('warnings',[]).append('报告模板在任务准备后发生变化；本次导出已重新验证并使用最新模板。')
    source_name=current_source
    main_path=out/report_filename(inspector,source_name=source_name)
    if main_path.resolve() in {Path(d['source']).resolve() for d in manifest['documents'].values()}:raise ValueError('最终报告不能覆盖原始输入资料')
    sample=dict(data.get('sample',{}));sample['job_dir']=str(root)
    sample['initial_read_count']=len({r.get('image_id') for r in data.get('image_reads',[]) if r.get('image_id') and images.get(r.get('image_id'),{}).get('document')=='actual'})
    sample['review_count']=sum(1 for f in fs if isinstance(f.get('review'),dict) and f.get('review',{}).get('performed'))
    try:
        started=datetime.fromisoformat(str(manifest.get('created','')).replace('Z','+00:00'))
        sample['elapsed_minutes']=max(0,round((datetime.now(timezone.utc)-started.astimezone(timezone.utc)).total_seconds()/60,1))
    except Exception:sample['elapsed_minutes']=''
    positions=[] if manifest['scope']!='parts' else None
    if positions is not None:
        for f in fs:
            if f['category']!='position':continue
            refs=[images[ev['image_id']]['path'] for ev in f.get('evidence',[]) if images[ev['image_id']]['document']=='current']
            actuals=[images[ev['image_id']]['path'] for ev in f.get('evidence',[]) if images[ev['image_id']]['document']=='actual']
            positions.append({'id':f['id'],'status':label(f,effective(f)),'reason':f['reason'],'reference':refs[0] if refs else '', 'actual':actuals[0] if actuals else ''})
    write_template_report(main_path,native_items(manifest,data),sample,inspector,state,template_value,selected_sheets=getattr(args,'report_sheets',None),positions=positions)
    from photo_order import sequence_pairs
    data.setdefault('initial_pairs',sequence_pairs(data['inventory'],data['image_reads'],manifest['images'],data.get('shared_photo_confirmations')))
    data.setdefault('delivery',{})['inspector']=inspector
    data['delivery']['review_bypassed']=bool(args.final and allow_current)
    data['delivery']['report_template']={k:live_template[k] for k in ('path','sha256','size','mtime_ns')}
    write(root/'evidence.json',data)
    result={'state':state,'summary':dict(summary),'category_summary':category_summary,'pending':[f['id'] for f in unresolved],'incomplete_stages':incomplete,'reports':[str(out/'差异报告.xlsx'),str(main_path)],'review_mode':'conversation_only','review_bypassed':bool(args.final and allow_current),'inspector':inspector}
    write(out/'summary.json',result);write(out/'audit.json',{'manifest':manifest,'evidence':data})
    print(json.dumps(result,ensure_ascii=False))

def decide(args):
    root=Path(args.job).resolve();data=read(root/'evidence.json');f=next((f for f in data['findings'] if f['id']==args.item),None)
    if not f:raise ValueError('项目不存在')
    f.setdefault('history',[]).append({'previous_human':f.get('human'),'time':datetime.now(timezone.utc).isoformat()})
    f['human']={'evidence_fingerprint':finding_fingerprint(f),'status':args.status,'note':args.note,'user_instruction':args.user_instruction,'time':datetime.now(timezone.utc).isoformat()}
    write(root/'evidence.json',data);emit(argparse.Namespace(job=str(root),final=False))

def finish(args):
    raise ValueError('R5已取消草稿网页；请在当前对话用自然语言复查、批量确认或指定例外')

def plan(args):
    from photo_order import sequence_pairs
    root=Path(args.job).resolve();data=read(root/'evidence.json');manifest=read(root/'manifest.json')
    if 'initial_pairs' not in data:
        data['initial_pairs']=sequence_pairs(data['inventory'],data['image_reads'],manifest['images'],data.get('shared_photo_confirmations'))
        data['initial_order_roles']=[{'image_id':r['image_id'],'role':r['role']} for r in data['image_reads']]
        write(root/'evidence.json',data)
    write(root/'photo_sequence.json',{'order_source':manifest['documents']['actual'].get('photo_order',{'source':'archive_or_document_entry_order'}),'initial_pairs':data['initial_pairs']})
    print(json.dumps({'sequence':str(root/'photo_sequence.json'),'initial_pairs':data['initial_pairs']},ensure_ascii=False))

def main():
    p=argparse.ArgumentParser(description=__doc__);sub=p.add_subparsers(dest='command',required=True)
    a=sub.add_parser('prepare');a.add_argument('--reference',required=True);a.add_argument('--photos',required=True);a.add_argument('--baseline');a.add_argument('--scope',choices=['parts','all','position'],default='parts');a.add_argument('--out',required=True);a.add_argument('--order');a.add_argument('--home');a.add_argument('--config');a.add_argument('--report-template');a.add_argument('--pcb-reference');a.add_argument('--no-pcb-reference',action='store_true');a.set_defaults(func=prepare)
    a=sub.add_parser('export');a.add_argument('--job',required=True);a.add_argument('--final',action='store_true');a.add_argument('--inspector');a.add_argument('--template');a.add_argument('--output');a.add_argument('--allow-unresolved','--current-verdict',dest='allow_unresolved',action='store_true');a.set_defaults(func=emit)
    a=sub.add_parser('check');a.add_argument('--job',required=True);a.set_defaults(func=check)
    a=sub.add_parser('plan');a.add_argument('--job',required=True);a.set_defaults(func=plan)
    a=sub.add_parser('decide');a.add_argument('--job',required=True);a.add_argument('--item',required=True);a.add_argument('--status',choices=list(STATUS),required=True);a.add_argument('--note',required=True);a.add_argument('--user-instruction',required=True);a.set_defaults(func=decide)
    args=p.parse_args();code=args.func(args)
    if code:raise SystemExit(code)

if __name__=='__main__':
    try:main()
    except Exception as e:print('错误：'+str(e),file=sys.stderr);raise SystemExit(1)
