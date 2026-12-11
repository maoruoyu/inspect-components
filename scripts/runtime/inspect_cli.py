#!/usr/bin/env python3
"""Inspection workflow 2: baseline -> actual -> review -> final export."""
import argparse
import asyncio
import base64
import copy
import difflib
import hashlib
import html
import io
import json
import os
from pathlib import Path
import re
import sys
import time
import uuid
import zipfile
from xml.etree import ElementTree as ET
from PIL import Image
import cli_base as base

HERE = Path(__file__).resolve().parent
VERSION = '2.0.0'
LABELS = {'pass':'符合','different':'存在差异','uncertain':'待复核','error':'执行失败',
          'unused':'不使用','recorded':'PCB已记录','missing':'缺少资料'}
DECISIONS = {'confirm','pass','fail','pending','accept_change','exclude'}


def dump(path, value):
    path = Path(path); path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix+'.tmp')
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8'); tmp.replace(path)


def sha(value):
    if not isinstance(value, bytes):
        value = json.dumps(value, sort_keys=True, ensure_ascii=False).encode()
    return hashlib.sha256(value).hexdigest()


def prompt(name):
    return (Path(os.environ['WORKFLOW_PROMPTS'])/(name+'.txt')).read_text(encoding='utf-8-sig')


def event(e, j, stage, **kw):
    j.setdefault('cli_events', []).append({'time':time.time(),'stage':stage,**kw});e.save_job(j)


def unpack_document(e, raw, name, directory):
    """Keep complete cell/paragraph text, plus source image evidence. No silent truncation."""
    text, images, warnings = e.unpack(raw, name, directory)
    if Path(name).suffix.lower() == '.xlsx':
        import openpyxl
        wb = openpyxl.load_workbook(io.BytesIO(raw), data_only=False)
        lines = []
        for ws in wb:
            lines.append('Sheet: '+ws.title)
            for row in ws:
                for c in row:
                    if c.value is not None or c.comment:
                        lines.append(f'{c.coordinate}: {c.value if c.value is not None else ""}')
                        if c.comment: lines.append(f'{c.coordinate} 批注: {c.comment.text}')
            for merged in ws.merged_cells.ranges: lines.append('合并单元格: '+str(merged))
        text = '\n'.join(lines)
        for ws in wb:
            if ws._charts:warnings.append('XLSX图表对象未渲染：'+ws.title+'；需完整外观核验时提供PDF')
        warnings.append('XLSX比较单元格值/公式/批注及内嵌位图；字体、边框、图表和绘图对象不作为已完整渲染内容')
    elif Path(name).suffix.lower() == '.docx':
        with zipfile.ZipFile(io.BytesIO(raw)) as z:
            lines=[]
            # Paragraphs and cells retain XML order; include headers/footers, notes and comments.
            for part in sorted(z.namelist()):
                if re.fullmatch(r'word/(document|header\d+|footer\d+|footnotes|endnotes|comments)\.xml', part):
                    root=ET.fromstring(z.read(part));ns={'w':'http://schemas.openxmlformats.org/wordprocessingml/2006/main'}
                    lines.append(part)
                    for node in root.iter():
                        if node.tag.endswith('}p'):
                            lines.append(''.join(n.text or '' for n in node.findall('.//w:t',ns)))
                        elif node.tag.endswith('}tc'):lines.append('[单元格]')
            text='\n'.join(lines)
    return {'name':name,'sha256':sha(raw),'text':text,'images':images,'warnings':warnings}


def resolve_path(value, config):
    p=Path(value).expanduser()
    return (Path(config['_path']).parent/p).resolve() if not p.is_absolute() else p.resolve()


def local_document(e, path, directory, order_file=None):
    p=Path(path).expanduser().resolve()
    if p.is_dir():
        sys.path.append(str(HERE.parent))
        from photo_order import unpack_directory
        return unpack_directory(e,p,directory,order_file)
    if not p.is_file():raise ValueError('找不到资料文件：'+str(p))
    if p.stat().st_size > int(os.environ['MAX_UPLOAD_MB'])*1024**2:raise ValueError('资料文件超过大小预算')
    result=unpack_document(e,p.read_bytes(),p.name,directory)
    result['source_path']=str(p)
    return result


def bundle_documents(e,path,directory):
    """An explicit two-upload bundle; never guess file roles from numeric order."""
    with zipfile.ZipFile(path) as z:
        e.check_archive(z)
        try: manifest=json.loads(z.read('manifest.json').decode('utf-8-sig'))
        except KeyError:raise ValueError('资料包需要manifest.json，明确baseline和current相对文件路径') from None
        result={}
        for role in ('baseline','current'):
            name=manifest.get(role,'')
            if not isinstance(name,str) or Path(name).suffix.lower() not in ('.pdf','.docx','.xlsx','.txt'):
                raise ValueError('资料包manifest必须指定支持的baseline/current文件')
            if name.startswith(('/','\\')) or '..' in name.replace('\\','/').split('/'):
                raise ValueError('资料包路径不合法')
            result[role]=unpack_document(e,z.read(name),name,directory)
        return result


def assign_images(doc, prefix):
    for i,p in enumerate(doc['images'],1):p['id']=f'{prefix}{i:03d}'


async def prepare(e,args,config,profile):
    directory=e.ROOT/uuid.uuid4().hex;directory.mkdir(parents=True)
    if args.bundle:
        if args.reference or args.baseline:raise ValueError('--bundle不能与--reference/--baseline同时使用')
        docs=bundle_documents(e,args.bundle,directory)
    else:
        if not args.reference:raise ValueError('需要--reference当前清单，或--bundle资料包')
        baseline=args.baseline or config.get('workflow',{}).get('baseline_file')
        if not baseline:raise ValueError('需要基线资料：--baseline、配置workflow.baseline_file或--bundle')
        docs={'baseline':local_document(e,resolve_path(baseline,config) if not args.baseline else baseline,directory),
              'current':local_document(e,args.reference,directory)}
    actual=local_document(e,args.photos,directory,getattr(args,'order',None))
    if not actual['images']:raise ValueError('实物照片文件中没有可读取图片')
    assign_images(docs['baseline'],'B');assign_images(docs['current'],'A');assign_images(actual,'P')
    for p in actual['images']:p['initial_row']=''
    j={'id':directory.name,'dir':str(directory),'created':time.time(),'workflow_version':2,
       'scope':base.SCOPE[args.scope], 'rows':[], 'photos':actual['images'],
       'reference_images':docs['current']['images'],'documents':docs,'warnings':actual['warnings']+sum([d['warnings'] for d in docs.values()],[]),
       'readings':{},'rotations':{},'position_results':{},'pairs':{},'cli_profile':profile,'cli_status':'prepared',
       'decisions':{},'review_history':[],'manual_mappings':{},'public_base':'','photo_order':actual.get('photo_order',{'source':'archive_or_document_entry_order'})}
    e.JOBS[j['id']]=j;e.save_job(j)
    return j


def load_job(e,value):
    path=Path(value).expanduser().resolve()
    if path.is_dir():path=path/'job.json'
    j=json.loads(path.read_text(encoding='utf-8'))
    if j.get('workflow_version')!=2:raise ValueError('这是旧版任务，请使用V2新建任务，不能混用旧缓存')
    if not re.fullmatch('[a-f0-9]{32}',str(j.get('id',''))):raise ValueError('任务编号无效')
    all_images=j['photos']+j['reference_images']+[p for d in j['documents'].values() for p in d['images']]
    for p in all_images:
        image=path.parent/Path(p['path'].replace('\\','/')).name
        if not image.is_file() or sha(image.read_bytes())!=p['digest']:raise ValueError('任务图片缺失或改变：'+p['id'])
        p['path']=str(image)
    j['dir']=str(path.parent);e.JOBS[j['id']]=j
    return j


async def baseline(e,j):
    if j.get('baseline_done'):return
    base.progress('阶段1：基线与当前资料全部文字比较')
    old,new=j['documents']['baseline'],j['documents']['current']
    # Full text is compared locally; context budgets cannot silently omit final rows.
    diff=list(difflib.unified_diff(old['text'].splitlines(),new['text'].splitlines(),fromfile='基线',tofile='当前',lineterm=''))
    j['text_diff']=diff
    findings=[]
    if diff:
        blocks=[];current=[]
        for line in diff[2:]:
            if line.startswith('@@') and current:blocks.append(current);current=[]
            current.append(line)
        if current:blocks.append(current)
        for i,block in enumerate(blocks,1):
            findings.append({'id':f'T{i:03d}','category':'baseline_text','title':'文字／表格差异 '+block[0],
                'status':'different','reason':'逐行完整比较发现内容变化，支持逐段人工确认',
                'before':'\n'.join(x for x in block if x.startswith(('-', ' '))),
                'after':'\n'.join(x for x in block if x.startswith(('+', ' '))),
                'diff':'\n'.join(block),'evidence':'全量提取文本本地比较，不依赖模型摘要'})
    else:
        findings=[{'id':'T001','category':'baseline_text','title':'全部提取文字／表格内容','status':'pass','reason':'全部提取文字一致','evidence':'本地逐行完整比较'}]
    left,right=old['images'],new['images']; used=set(); pairs=[]
    # Exact pixels first. Modified/reordered images are matched using visual descriptors.
    unmatched=[]
    for p in left:
        matches=[q for q in right if q['digest']==p['digest'] and q['id'] not in used]
        if matches:
            q=matches[0];used.add(q['id']);pairs.append((p,q,'相同图像像素摘要'))
        else:unmatched.append(p)
    remaining=[p for p in right if p['id'] not in used]
    descriptors={}
    if unmatched and remaining:
        for p in unmatched+remaining:
            key='descriptor:'+p['id']
            if key not in j.setdefault('baseline_cache',{}):
                try:
                    value,raw=await e.model_call(prompt('DESCRIBE_IMAGE'),[p['path']])
                    if not isinstance(value.get('description'),str):raise ValueError('图像描述字段无效')
                    j['baseline_cache'][key]={'value':value,'raw':raw}
                except Exception as exc:j['baseline_cache'][key]={'error':e.clean_error(exc)}
                e.save_job(j)
            descriptors[p['id']]=j['baseline_cache'][key]
        try:
            mapping,raw=await e.model_call(prompt('PAIR_IMAGES'),context=json.dumps({'baseline':[{'id':p['id'],'name':p['name'],'description':descriptors[p['id']]} for p in unmatched],
                'current':[{'id':p['id'],'name':p['name'],'description':descriptors[p['id']]} for p in remaining]},ensure_ascii=False))
            j['baseline_pair_reply']=raw
            if not isinstance(mapping.get('pairs'),list):raise ValueError('配对输出无效')
            seen=set()
            for m in mapping['pairs']:
                if not isinstance(m,dict) or m.get('certain') is not True:continue
                p=next((p for p in unmatched if p['id']==m.get('baseline')),None)
                q=next((q for q in remaining if q['id']==m.get('current')),None)
                if not p or not q or p['id'] in seen or q['id'] in used:raise ValueError('配对重复或越界，拒绝自动配对')
                if descriptors[p['id']].get('error') or descriptors[q['id']].get('error'):continue
                seen.add(p['id']);used.add(q['id']);pairs.append((p,q,str(m.get('reason','描述对应，仍需双图核验'))))
            unmatched=[p for p in unmatched if p['id'] not in seen]
        except Exception as exc:
            used={q['id'] for p,q,r in pairs if r=='相同图像像素摘要'}
            pairs=[x for x in pairs if x[2]=='相同图像像素摘要']
            unmatched=[p for p in left if p['id'] not in {x[0]['id'] for x in pairs}]
            j['warnings'].append('图像自动配对失败，未强制按页序对应：'+e.clean_error(exc))
    for p,q,reason in pairs:
        status='pass';result={'evidence':'原始转换像素一致'}
        if p['digest']!=q['digest']:
            key='compare:'+p['id']+':'+q['id']
            if key not in j.setdefault('baseline_cache',{}):
                try:
                    result,raw=await e.model_call(prompt('BASELINE_IMAGE'),[p['path'],q['path']])
                    validate_comparison(result)
                    first=copy.deepcopy(result)
                    if result['status']!='pass':
                        second,raw2=await e.model_call(prompt('BASELINE_IMAGE')+'\n这是问题项专项复查，独立查看两图，不迎合第一次判断。',[p['path'],q['path']])
                        validate_comparison(second)
                        result['review_result']=second;result['review_raw']=raw2
                        if second['status']!=first['status']:
                            result['status']='uncertain';result['evidence']+='；两次判断冲突，交人工复核'
                    j['baseline_cache'][key]={'result':result,'raw':raw,'first_result':first}
                except Exception as exc:j['baseline_cache'][key]={'result':{'status':'error','evidence':e.clean_error(exc)}}
                e.save_job(j)
            result=j['baseline_cache'][key]['result'];status=result['status']
        findings.append({'id':f'B{sum(f["category"]=="baseline_image" for f in findings)+1:03d}','category':'baseline_image','title':p['name']+' ↔ '+q['name'],
            'status':status,'reason':reason,'baseline_image':p,'current_image':q,'analysis':result,'evidence':result.get('evidence','')})
    for side,images in [('baseline',unmatched),('current',[q for q in right if q['id'] not in used])]:
        for p in images:
            findings.append({'id':f'B{sum(f["category"]=="baseline_image" for f in findings)+1:03d}','category':'baseline_image','title':'未对应图片：'+p['name'],
                'status':'uncertain','reason':'仅一侧出现／无法可靠对应，不能直接认定新增或删除',side+'_image':p})
    if not left and not right:
        j['warnings'].append('两份资料均未提取到图片，图像覆盖范围为空；文字比较仍已执行')
    j['baseline_findings']=findings;j['baseline_done']=True;event(e,j,'baseline_completed')


def validate_comparison(v):
    if v.get('status') not in ('pass','different','uncertain'):raise ValueError('对比状态无效')
    if not isinstance(v.get('evidence'),str) or not v['evidence'].strip():raise ValueError('缺少对比证据')
    if not isinstance(v.get('differences',[]),list):raise ValueError('差异列表类型无效')
    if v.get('differences'):v['status']='different'
    elif v['status']=='different':v['status']='uncertain'
    if v['status']=='pass' and not str(v.get('coverage','')).strip():v['status']='uncertain'
    if v.get('uncertain') and v['status']=='pass':v['status']='uncertain'


async def inventory(e,j):
    if j.get('inventory_done'):return
    if j['scope']=='仅位置图':j['inventory_done']=True;return
    d=j['documents']['current']
    v,raw=await e.model_call(e.INVENTORY_PROMPT,context=d['text'],images=[] if d['text'].strip() else [p['path'] for p in d['images']])
    rows=v.get('rows')
    if not isinstance(rows,list) or not rows or any(not isinstance(r,dict) for r in rows):raise ValueError('清单提取失败，不能继续实物核验')
    for i,r in enumerate(rows,1):
        r['id']=f'R{i:03d}';r['kind']='pcb' if r.get('kind')=='pcb' else 'component'
        for field in ('name','model','reference_version','board_id'):
            if not isinstance(r.get(field,''),str):raise ValueError('清单字段类型无效：'+field)
        if type(r.get('unused',False)) is not bool:raise ValueError('unused必须为布尔值')
        for field in ('approved_markings','specifications'):
            if not isinstance(r.get(field,[]),list) or any(not isinstance(s,str) for s in r.get(field,[])):raise ValueError(field+'必须是字符串数组')
    j['rows']=rows;j['inventory_raw']=raw;j['inventory_done']=True
    if isinstance(v.get('sample'),dict):j['sample']=v['sample']
    e.save_job(j)


def identities(e,row):
    return {e.norm(x) for x in [row.get('model','')]+row.get('approved_markings',[]) if e.norm(x)}


def reading_tokens(e,r):
    if r.get('error') or r.get('conflict'):return set()
    # A marking can be partial relative to a sales model but complete as an approved marking.
    return {e.norm(x) for x in r.get('models',[])+r.get('fragments',[]) if e.norm(x)}


def reconcile(e,j):
    photos=[p for p in j['photos'] if e.combine_reads(j['readings'].get(p['id'],[])).get('role')!='position']
    # PCB is independent even where the input main list did not contain PCB rows.
    pcbs=[p for p in photos if e.combine_reads(j['readings'].get(p['id'],[])).get('role')=='pcb']
    if not any(r['kind']=='pcb' for r in j['rows']):
        for p in pcbs:
            r=e.combine_reads(j['readings'].get(p['id'],[]))
            j['rows'].append({'id':f'R{len(j["rows"])+1:03d}','kind':'pcb','name':r.get('name') or p['name'],
                'model':'','reference_version':'','board_id':'','generated_from_photo':p['id'],'unused':False})
    readings={p['id']:e.combine_reads(j['readings'].get(p['id'],[])) for p in photos}
    for kind in ('component','pcb'):
        rows=[r for r in j['rows'] if r['kind']==kind and not r.get('unused')]
        pics=[p for p in photos if (readings[p['id']].get('role')=='pcb')==(kind=='pcb')]
        for i,p in enumerate(pics):p['initial_row']=rows[i]['id'] if i<len(rows) else ''
    j.setdefault('initial_photo_sequence',[{'photo_id':p['id'],'item_id':p.get('initial_row',''),'filename':p['name']} for p in photos])
    candidates={}
    for row in j['rows']:
        if row.get('unused'):continue
        matches=[]
        for p in photos:
            r=readings[p['id']]
            if not r.get('evidence') or r.get('conflict') or r.get('error'):continue
            if row['kind']=='component':
                tokens=reading_tokens(e,r)
                full={e.norm(x) for x in e.complete_models(r)}
                ok=r.get('role')=='component' and bool((tokens & {e.norm(x) for x in row.get('approved_markings',[])}) or (full & identities(e,row)))
            else:
                ok=r.get('role')=='pcb' and bool(row.get('board_id')) and e.norm(row['board_id'])==e.norm(r.get('board_id',''))
            if ok:matches.append(p['id'])
        candidates[row['id']]=matches
    usage={}
    for rid,pids in candidates.items():
        for pid in pids:usage.setdefault(pid,[]).append(rid)
    assignments=dict(j.get('manual_mappings',{}));used=set(assignments.values())
    if j.get('sequence_review_done'):
        # Preserve verified initial slots, then correct unique identities only after review.
        for p in photos:
            rid=p['initial_row']
            if rid and rid not in assignments and p['id'] in candidates.get(rid,[]) and p['id'] not in used:
                assignments[rid]=p['id'];used.add(p['id'])
        for rid,pids in candidates.items():
            if rid not in assignments and len(pids)==1 and len(usage[pids[0]])==1 and pids[0] not in used:
                assignments[rid]=pids[0];used.add(pids[0])
    for p in photos:
        rid=p['initial_row']
        if rid and rid not in assignments and p['id'] not in used:assignments[rid]=p['id'];used.add(p['id'])
    results=[];corrections=[]
    for row in j['rows']:
        pid=assignments.get(row['id'],'');p=next((p for p in photos if p['id']==pid),{})
        r=readings.get(pid,{})
        status='uncertain';reason='缺少对应照片'
        if row.get('unused'):status='unused';reason='当前清单明确不使用'
        elif r.get('error'):status='error';reason=r['error']
        elif r.get('conflict'):reason='首读与复查证据冲突，需人工判定'
        elif pid:
            if not r.get('evidence'):reason='没有可核验的图像文字证据'
            elif row['kind']=='component':
                full={e.norm(x) for x in e.complete_models(r)}
                approved={e.norm(x) for x in row.get('approved_markings',[])}
                if r.get('role')=='component' and ((full & identities(e,row)) or (reading_tokens(e,r)&approved)):
                    status='pass';reason='完整型号或清单明确认可的丝印对应；不代表电性能实测'
                elif e.complete_models(r):status='different';reason='可见完整型号与当前清单不同'
                else:reason='未获得当前型号或认可丝印的充分证据'
            elif r.get('role')=='pcb' and r.get('version_complete') is True and str(r.get('version','')).strip():
                if row.get('board_id') and e.norm(row['board_id'])!=e.norm(r.get('board_id','')):reason='PCB身份无法确认'
                else:status='recorded';reason='记录实物版本；允许与参考版本值不同，不据此认定版本合格'
            else:reason='PCB版本未读完整'
        if row['id'] not in j.get('manual_mappings',{}) and pid and len(usage.get(pid,[]))>1:
            status='uncertain';reason='多个清单项目共享同一型号候选，无法唯一确定位置；保留顺序供人工复核'
        if p and p.get('initial_row')!=row['id']:corrections.append({'photo_id':pid,'from':p.get('initial_row'),'to':row['id'],'evidence':r.get('evidence','')})
        results.append({'row':row,'photo_id':pid,'filename':p.get('name',''),'status':status,'reason':reason,'reading':r,'angle':r.get('angle',0)})
    j.update(results=results,corrections=corrections,unmatched=[p for p in photos if p['id'] not in used])
    e.save_job(j)


async def reread(e,j,p,reason):
    prior=e.combine_reads(j['readings'].get(p['id'],[]))
    img=Path(p['path']);variant='original'
    box=prior.get('review_region')
    if isinstance(box,list) and len(box)==4 and all(isinstance(x,(int,float)) and not isinstance(x,bool) for x in box) and 0<=box[0]<box[2]<=1 and 0<=box[1]<box[3]<=1:
        img=Path(j['dir'])/(p['id']+'_review_crop.png')
        with Image.open(p['path']) as im:
            coords=(int(box[0]*im.width),int(box[1]*im.height),int(box[2]*im.width),int(box[3]*im.height))
            if coords[2]>coords[0] and coords[3]>coords[1]:
                im.crop(coords).save(img,'PNG');variant='crop_original_pixels'
            else:img=Path(p['path'])
    # Rotation only when the model reported an orientation issue. No blind 3-angle loop.
    if prior.get('orientation_issue') is True:
        img=Path(j['dir'])/(p['id']+'_review90.png')
        with Image.open(p['path']) as im:im.transpose(Image.Transpose.ROTATE_270).save(img,'PNG')
        variant='clockwise90'
    try:
        v,raw=await e.model_call(e.READ_PROMPT+'\n'+prompt('REVIEW_READ'),[img],context='复查原因：'+reason+'。只读取实际可见证据，不要按期望补全。')
        e.validate_reading(v);v.update(raw_reply=raw,angle=90 if variant=='clockwise90' else 0,review=True)
    except Exception as exc:v={'role':'unknown','error':e.clean_error(exc),'review':True,'angle':0}
    j['readings'].setdefault(p['id'],[]).append(v)
    j['review_history'].append({'time':time.time(),'photo_id':p['id'],'reason':reason,'variant':variant,'reading':v})
    e.save_job(j)

def wrong_order_target(e,j,item):
    """Return a unique alternate row only when the current photo has explicit identity text."""
    pid=item.get('photo_id');reading=(item.get('reading') or {})
    if not pid or reading.get('error') or reading.get('conflict') or not reading.get('evidence'):return ''
    targets=[]
    for row in j['rows']:
        if row.get('unused') or row['id']==item['row']['id']:continue
        if row['kind']=='component' and reading.get('role')=='component':
            full={e.norm(x) for x in e.complete_models(reading)}
            approved={e.norm(x) for x in row.get('approved_markings',[])}
            if full and ((full&identities(e,row)) or (reading_tokens(e,reading)&approved)):targets.append(row['id'])
        elif row['kind']=='pcb' and reading.get('role')=='pcb' and row.get('board_id') and e.norm(row['board_id'])==e.norm(reading.get('board_id','')):
            targets.append(row['id'])
    return targets[0] if len(targets)==1 else ''


async def actual(e,j,retry=False):
    await inventory(e,j)
    if j['scope']!='仅位置图':
        for p in j['photos']:
            if retry and p['id'] in j['readings'] and all(r.get('error') for r in j['readings'][p['id']]):
                j.setdefault('previous_readings',[]).append({'photo_id':p['id'],'reads':j['readings'].pop(p['id'])})
            base.progress('阶段2：首轮读图 '+p['id']+' '+p['name'])
            await e.read_photo(e.Task(j['id'],p['id']))
        reconcile(e,j)
        for item in list(j['results']):
            pid=item['photo_id']
            target=wrong_order_target(e,j,item)
            if pid and target and pid not in j.setdefault('auto_reviewed',[]):
                p=next(p for p in j['photos'] if p['id']==pid)
                base.progress('阶段3：照片错序专项复查 '+pid)
                await reread(e,j,p,'当前顺序对应不符，明确读数唯一对应 '+target+'；仅复核是否需要纠正照片顺序')
                j['auto_reviewed'].append(pid);e.save_job(j)
        j['sequence_review_done']=True
        reconcile(e,j)
    else:j['results']=[];j['unmatched']=[]
    if j['scope']!='元器件及PCB':await positions(e,j,retry)
    j['cli_status']='awaiting_review';event(e,j,'automatic_completed')


async def positions(e,j,retry=False):
    for p in j['reference_images']+j['photos']:
        await e.read_photo(e.Task(j['id'],p['id']))
    refs=[p for p in j['reference_images'] if e.combine_reads(j['readings'].get(p['id'],[])).get('role')=='position']
    photos=[p for p in j['photos'] if e.combine_reads(j['readings'].get(p['id'],[])).get('role')=='position']
    if not photos:photos=[p for p in j['photos'] if e.combine_reads(j['readings'].get(p['id'],[])).get('role')=='pcb']
    if not refs or not photos:
        j['position_missing']=True;e.save_job(j);return
    j['position_missing']=False
    for i in range(max(len(refs),len(photos))):
        key=f'L{i+1:03d}';pair={'reference':refs[i] if i<len(refs) else None,'actual':photos[i] if i<len(photos) else None}
        j['pairs'][key]=pair
        if key in j['position_results'] and not(retry and j['position_results'][key].get('error')):continue
        if not all(pair.values()):j['position_results'][key]={'status':'uncertain','evidence':'缺少一侧对应图片'};continue
        try:
            v,raw=await e.model_call(prompt('POSITION_COMPARE'),[pair['reference']['path'],pair['actual']['path']]);validate_comparison(v)
            v['raw_reply']=raw
            if v['status']!='pass':
                second,raw2=await e.model_call(prompt('POSITION_COMPARE')+'\n这是问题项专项复查，独立查看两图，不要迎合首次结论。',[pair['reference']['path'],pair['actual']['path']]);validate_comparison(second)
                v['review_result']=second;v['review_raw']=raw2
                if second['status']!=v['status']:v['status']='uncertain';v['evidence']+='；两次分析结论不一致'
            j['position_results'][key]=v
        except Exception as exc:j['position_results'][key]={'status':'error','error':e.clean_error(exc),'evidence':e.clean_error(exc)}
        e.save_job(j)


def signature_evidence(v):
    # Task folders can move between computers; image identity is its digest, not absolute path.
    if isinstance(v,dict):return {k:signature_evidence(x) for k,x in v.items() if k!='path'}
    if isinstance(v,list):return [signature_evidence(x) for x in v]
    return v


def findings(j):
    out=copy.deepcopy(j.get('baseline_findings',[]))
    for item in j.get('results',[]):
        p=next((p for p in j['photos'] if p['id']==item['photo_id']),None)
        out.append({'id':item['row']['id'],'category':'actual','title':item['row']['name'],'status':item['status'],
            'reason':item['reason'],'evidence':item['reading'].get('evidence',''),'expected':item['row'],
            'observed':item['reading'],'actual_image':p,'photo_id':item['photo_id']})
    for key,v in j['position_results'].items():
        pair=j['pairs'][key]
        out.append({'id':key,'category':'position','title':'位置图 '+key,'status':v['status'],'evidence':v.get('evidence',''),
            'analysis':v,'baseline_image':pair['reference'],'actual_image':pair['actual']})
    if j.get('position_missing'):out.append({'id':'L000','category':'position','title':'位置图任务未完成','status':'missing','reason':'缺少可可靠分类的位置图，未强行配图'})
    for p in j.get('unmatched',[]):out.append({'id':'U'+p['id'][1:],'category':'unmatched','title':'未对应照片 '+p['name'],'status':'uncertain','actual_image':p,'reason':'未用于任何主要元器件／PCB项目'})
    for f in out:
        f['fingerprint']=sha(signature_evidence({k:v for k,v in f.items() if k!='fingerprint'}))
        d=j.get('decisions',{}).get(f['id'])
        if d and d['fingerprint']==f['fingerprint']:f['decision']=d
        elif d:f['stale_decision']=True
    return out


def revision(j):return sha([(f['id'],f['fingerprint']) for f in findings(j)])


def unresolved(f):
    d=f.get('decision')
    if not d:return f['status'] not in ('pass','recorded','unused')
    if d['action']=='pending':return True
    if d['action']=='confirm':return f['status'] in ('uncertain','error','missing')
    return False


def apply_decisions(e,j,payload):
    if payload.get('job_id')!=j['id'] or payload.get('revision')!=revision(j):raise ValueError('审核文件任务或结果版本不匹配，请重新生成审核页')
    entries=payload.get('decisions')
    if not isinstance(entries,list):raise ValueError('审核文件decisions必须为数组')
    fs={f['id']:f for f in findings(j)};seen=set();validated=[]
    for d in entries:
        if not isinstance(d,dict):raise ValueError('审核条目无效')
        ident=d.get('id');action=d.get('action');note=d.get('note','')
        if ident not in fs or ident in seen:raise ValueError('审核项目不存在或重复：'+str(ident))
        seen.add(ident)
        if action not in DECISIONS:raise ValueError('不支持的人工判定')
        if not isinstance(note,str) or not note.strip():raise ValueError('人工判定必须填写依据')
        if action=='accept_change' and not fs[ident]['category'].startswith('baseline'):raise ValueError('接受变更仅适用于基线比较')
        if action=='exclude' and fs[ident]['category']!='unmatched':raise ValueError('排除仅适用于未对应照片，需注明理由')
        validated.append((ident,{'action':action,'note':note.strip(),'fingerprint':fs[ident]['fingerprint'],'time':time.time()}))
    for ident,d in validated:
        j.setdefault('decision_history',[]).append({'id':ident,'previous':j['decisions'].get(ident),'new':d})
        j['decisions'][ident]=d
    j['cli_status']='awaiting_review';event(e,j,'manual_decisions',ids=[x[0] for x in validated])


def summary(j):
    fs=findings(j)
    return {'job_id':j['id'],'job_file':str(Path(j['dir'])/'job.json'),'status':j.get('cli_status','awaiting_review'),
        'pending_count':sum(unresolved(f) for f in fs),'revision':revision(j),'warnings':j['warnings']}


def decision_label(f):
    d=f.get('decision')
    if not d:return '未人工判定'
    return {'confirm':'确认自动结论','pass':'人工判符合','fail':'人工判不符合','pending':'待补资料／复核','accept_change':'接受基线变更','exclude':'排除无关照片'}[d['action']]


def excel_value(v):
    s=str(v if v is not None else '')
    # Keep spreadsheet formula injection out of model/file-derived text.
    return "'"+s if s.startswith(('=','+','-','@')) else s


def write_book(path,groups,j,phase,embed=True):
    import openpyxl
    from openpyxl.styles import Alignment, Font
    from openpyxl.drawing.image import Image as XLImage
    wb=openpyxl.Workbook();wb.remove(wb.active)
    for name,items in groups:
        ws=wb.create_sheet(name)
        ws.append([phase,'任务 '+j['id'],'原始自动结论和人工判定分开保留'])
        ws.append(['编号','项目','自动结果','人工判定','依据／备注','期望／基线','实际／当前','参考图','当前／实物图'])
        for index,f in enumerate(items,3):
            reason='\n'.join(str(f.get(k,'')) for k in ('reason','evidence') if f.get(k))
            if f.get('decision'):reason+='\n人工依据：'+f['decision']['note']
            before=f.get('before') or json.dumps(f.get('expected',{}),ensure_ascii=False)
            after=f.get('after') or json.dumps(f.get('observed',f.get('analysis',{})),ensure_ascii=False)
            # Excel cell hard limit. Full text and model JSON remain in evidence files.
            values=[f['id'],f['title'],LABELS[f['status']],decision_label(f),reason,before,after,'','']
            ws.append([excel_value(v)[:30000] for v in values])
            ws.row_dimensions[index].height=110
            if embed:
                for col,key in [('H','baseline_image'),('I','actual_image' if f.get('actual_image') else 'current_image')]:
                    p=f.get(key)
                    if p:
                        im=XLImage(p['path']);scale=min(240/im.width,140/im.height,1)
                        im.width*=scale;im.height*=scale;ws.add_image(im,f'{col}{index}')
        for row in ws:
            for c in row:c.alignment=Alignment(wrap_text=True,vertical='top');c.font=Font(name='宋体',size=10,color='000000')
        for col,width in {'A':12,'B':28,'C':18,'D':22,'E':52,'F':45,'G':45,'H':36,'I':36}.items():ws.column_dimensions[col].width=width
        ws.freeze_panes='C3';ws.auto_filter.ref=f'A2:I{max(2,ws.max_row)}'
    info=wb.create_sheet('范围与说明');info.append(['阶段',phase])
    info.append(['完整证据','audit.json、基线文字差异.txt；Excel长文字超30000字时仅显示前段，完整内容在audit.json'])
    info.append(['结论范围','图像与资料核验，不代表电气性能试验；PCB版本仅记录'])
    for warning in j['warnings']:info.append(['提示',excel_value(warning)])
    wb.save(path)


def export_reports(e,j,args,config,final=False):
    fs=findings(j);dest=Path(args.output).expanduser().resolve() if args.output else Path(config['runtime']['output_dir'])/j['id']/('final' if final else 'draft')
    dest.mkdir(parents=True,exist_ok=True)
    phase='正式结果（含未解决项）' if final and any(unresolved(f) for f in fs) else ('正式结果' if final else '待审核草稿')
    if final and j.get('review_bypassed'):phase='最终报告（按当前判定导出，未进行二次审核；未决项原样保留）'
    sheets=set(args.sheets.split(',')) if args.sheets!='all' else {'main','position','baseline'}
    groups=[]
    if 'main' in sheets:groups.append(('主要元器件清单检验报告',[f for f in fs if f['category']=='actual']))
    if 'position' in sheets and j['scope']!='元器件及PCB':groups.append(('位置图对比',[f for f in fs if f['category']=='position']))
    if not groups:groups=[('主要元器件清单检验报告',[])]
    sys.path.append(str(HERE.parent))
    from report_delivery import write_template_report,report_filename,cli_items
    inspector=getattr(args,'inspector',None)
    if inspector is None:inspector=j.get('inspector','')
    current_doc=next((d for key,d in j.get('documents',{}).items() if key in ('current','reference')), {})
    main_path=dest/report_filename(inspector,source_name=current_doc.get('source_path',''))
    if main_path.resolve() in {Path(d['source_path']).resolve() for d in j['documents'].values() if d.get('source_path')}:raise ValueError('最终报告不能覆盖输入资料')
    positions=[] if j['scope']!='元器件及PCB' else None
    if positions is not None:
        for f in fs:
            if f['category']=='position':positions.append({'id':f['id'],'status':LABELS[f['status']], 'reason':f.get('evidence',f.get('reason','')),
                'reference':(f.get('baseline_image') or {}).get('path',''),'actual':(f.get('actual_image') or {}).get('path','')})
    report_sheets=getattr(args,'report_sheets',None)
    if report_sheets is None and args.sheets!='all':
        report_sheets=['主要元器件清单检验报告']+(['元器件位置图对比'] if 'position' in sheets and positions is not None else [])
    template_value=getattr(args,'template',None) or config.get('templates',{}).get('report')
    write_template_report(main_path,cli_items(j,fs),{**j.get('sample',{}),'job_dir':j['dir']},inspector,phase,template_value,selected_sheets=report_sheets,positions=positions)
    diffgroups=[]
    if 'baseline' in sheets:diffgroups.append(('基线资料差异',[f for f in fs if f['category'].startswith('baseline')]))
    diffgroups.extend([('实物差异与复核',[f for f in fs if f['category']=='actual' and f['status'] not in ('pass','recorded','unused')]),
                       ('未对应照片',[f for f in fs if f['category']=='unmatched'])])
    if 'position' in sheets:diffgroups.append(('位置图差异',[f for f in fs if f['category']=='position' and f['status']!='pass']))
    write_book(dest/'差异报告.xlsx',diffgroups,j,phase)
    (dest/'基线文字差异.txt').write_text('\n'.join(j.get('text_diff',[])),encoding='utf-8')
    dump(dest/'audit.json',{'phase':phase,'job':j,'findings':fs})
    s=summary(j);s.update(output_dir=str(dest),phase=phase,files={n:str(dest/n) for n in ('差异报告.xlsx','audit.json','基线文字差异.txt')});s['files']['主要元器件清单检验报告.xlsx']=str(main_path)
    dump(dest/'summary.json',s);return s


def preview(j,destination=None):
    raise ValueError('R5已取消HTML草稿网页；请在当前对话完成复查')
    fs=findings(j);rev=revision(j)
    dest=Path(destination).expanduser().resolve() if destination else Path(j['dir'])/'review.html'
    dest.parent.mkdir(parents=True,exist_ok=True)
    assets=dest.parent/(dest.stem+'_assets');assets.mkdir(exist_ok=True)
    cards=[]
    for f in fs:
        images=[]
        for key,label in [('baseline_image','基线／参考'),('current_image','当前资料'),('actual_image','实物')]:
            p=f.get(key)
            if p:
                import shutil
                target=assets/(p['digest']+'.png')
                if not target.exists():shutil.copy2(p['path'],target)
                images.append(f'<figure><figcaption>{label}：{html.escape(p["name"])}</figcaption><a href="{assets.name}/{target.name}" target="_blank"><img src="{assets.name}/{target.name}" loading="lazy"></a></figure>')
        d=f.get('decision',{});options='<option value="">不修改</option>'
        for action,title in [('confirm','确认自动结论'),('pass','人工判符合'),('fail','人工判不符合'),('pending','待补资料／复核')]+([('accept_change','接受基线变更')] if f['category'].startswith('baseline') else [])+([('exclude','排除无关照片')] if f['category']=='unmatched' else []):
            options+=f'<option value="{action}" '+('selected' if d.get('action')==action else '')+'>'+title+'</option>'
        detail={k:v for k,v in f.items() if k not in ('baseline_image','actual_image','current_image','fingerprint','decision')}
        cards.append(f'<article data-id="{f["id"]}" data-problem="{str(unresolved(f)).lower()}"><h2>{f["id"]} {html.escape(f["title"])}</h2><p>自动：{LABELS[f["status"]]}　人工：{decision_label(f)}</p><div class="images">'+''.join(images)+'</div><details><summary>完整文字、分析和证据</summary><pre>'+html.escape(json.dumps(detail,ensure_ascii=False,indent=2))+'</pre></details><label>人工判定 <select>'+options+'</select></label><textarea placeholder="填写判定依据；不填写不能导入">'+html.escape(d.get('note',''))+'</textarea></article>')
    data=json.dumps({'job_id':j['id'],'revision':rev},ensure_ascii=False).replace('<','\\u003c')
    page='''<!doctype html><html lang="zh-CN"><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>核验结果人工审核</title>
<style>body{font:16px sans-serif;margin:0;background:#f3f4f6;color:#161616}header{position:sticky;top:0;background:white;padding:16px;border-bottom:1px solid #aaa;z-index:1}main{max-width:1500px;margin:auto}article{background:white;margin:16px;padding:20px;border:1px solid #aaa;border-radius:8px}h2{font-size:19px}.images{display:flex;gap:12px;flex-wrap:wrap}figure{margin:4px;flex:1;min-width:280px}img{width:100%;height:430px;object-fit:contain}pre{white-space:pre-wrap;overflow-wrap:anywhere;max-height:650px;overflow:auto}select,button,textarea{font:inherit;padding:8px;margin:6px}textarea{display:block;width:94%;height:65px}button{cursor:pointer}#status{color:#9a3300}</style>
<header><strong>待审核结果</strong> <label><input type="checkbox" id="problems">只看未解决项</label><button id="save">保存人工判定JSON</button><span id="status"></span><p>图片点击可打开原图。页面离线运行；保存的JSON需用CLI apply命令导入，随后finalize生成正式报告。刷新页面前请保存。浏览器下载不等于任务已更新。</p></header><main>CARDS</main><script>
const task=TASK;
document.getElementById('problems').onchange=e=>document.querySelectorAll('article').forEach(a=>a.hidden=e.target.checked&&a.dataset.problem!=='true');
document.getElementById('save').onclick=()=>{const decisions=[];for(const a of document.querySelectorAll('article')){const action=a.querySelector('select').value;if(!action)continue;const note=a.querySelector('textarea').value.trim();if(!note){document.getElementById('status').textContent=a.dataset.id+' 缺少判定依据';return;}decisions.push({id:a.dataset.id,action,note});}const url=URL.createObjectURL(new Blob([JSON.stringify({...task,decisions},null,2)],{type:'application/json'}));const a=document.createElement('a');a.href=url;a.download='decisions_'+task.job_id+'.json';a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);document.getElementById('status').textContent='已发起下载，请导入CLI；共'+decisions.length+'项';};
</script></html>'''.replace('CARDS',''.join(cards)).replace('TASK',data)
    dest.write_text(page,encoding='utf-8');return str(dest)


async def dispatch(args):
    config=base.read_config(args.config);e,profile=base.load_engine(config)
    e.READ_PROMPT+='\n文件名仅为文件标识，不是器件身份；先按输入照片顺序对应清单，问题项再复查错序。不得要求重命名，不得因文件名是流水号就认为对应无效。'
    os.environ['WORKFLOW_PROMPTS']=config['runtime']['prompts_dir']
    for name in ('DESCRIBE_IMAGE','PAIR_IMAGES','BASELINE_IMAGE','REVIEW_READ','POSITION_COMPARE'):
        content=prompt(name);profile.setdefault('workflow_prompts',{})[name]=sha(content)
    profile['code_sha256']=sha((HERE/'inspection_engine.py').read_bytes()+(HERE/'inspect_cli.py').read_bytes())
    profile['sha256']=sha(profile)
    if args.command=='doctor':
        if args.check_model:
            v,_=await e.model_call('只输出JSON：{"ok":true}',context='连通性测试')
            if v.get('ok') is not True:raise ValueError('连通性测试未返回有效结果')
        base.emit({'status':'ok','offline':not args.check_model,'message':'依赖和配置通过；非视觉准确率测试'},args);return 0
    j=await prepare(e,args,config,profile) if args.command=='run' else load_job(e,args.job)
    base.progress('任务文件：'+str(Path(j['dir'])/'job.json'))
    with base.job_lock(j):
        if args.command in ('run','resume'):
            if j['cli_profile']['sha256']!=profile['sha256']:raise ValueError('配置／提示词变化，请新建对照任务，不能混用缓存')
            if args.command=='resume' and args.retry_failed:
                j['baseline_cache']={k:v for k,v in j.get('baseline_cache',{}).items() if not v.get('error') and v.get('result',{}).get('status')!='error'}
                j['baseline_done']=False
            await baseline(e,j)
            await actual(e,j,getattr(args,'retry_failed',False))
        elif args.command=='review':
            ident=args.item.upper()
            if ident.startswith(('P','R')):
                if ident.startswith('R'):
                    item=next((i for i in j.get('results',[]) if i['row']['id']==ident),None)
                    if not item or not item['photo_id']:raise ValueError('该项目没有可复查照片')
                    ident=item['photo_id']
                p=next((p for p in j['photos'] if p['id']==ident),None)
                if not p:raise ValueError('照片编号不存在')
                await reread(e,j,p,'人工要求再次核验');reconcile(e,j)
            elif ident.startswith('B'):
                f=next((f for f in j['baseline_findings'] if f['id']==ident),None)
                if not f or not f.get('baseline_image') or not f.get('current_image'):raise ValueError('未配对图片请先人工判断，不能执行双图复查')
                v,raw=await e.model_call(prompt('BASELINE_IMAGE'),[f['baseline_image']['path'],f['current_image']['path']]);validate_comparison(v)
                j['review_history'].append({'id':ident,'previous':copy.deepcopy(f),'time':time.time()});f.update(status=v['status'],analysis=v,evidence=v['evidence'],raw_reply=raw)
            elif ident.startswith('L'):
                j['position_results'].pop(ident,None);await positions(e,j)
            else:raise ValueError('支持P/R/B/L编号复查')
            j['cli_status']='awaiting_review';event(e,j,'manual_review',id=ident,profile=profile)
        elif args.command=='map':
            row=next((r for r in j['rows'] if r['id']==args.row.upper()),None);pid=args.photo.upper()
            if not row or row.get('unused') or not any(p['id']==pid for p in j['photos']):raise ValueError('项目／照片不存在，或项目标注不使用')
            other=[r for r,p in j['manual_mappings'].items() if p==pid and r!=row['id']]
            if other and not args.swap:raise ValueError('照片已有人工对应，可加--swap交换两行照片')
            if args.swap:
                previous=next((r for r in j['results'] if r['row']['id']==row['id']),{})
                owner=next((r for r in j['results'] if r['photo_id']==pid and r['row']['id']!=row['id']),None)
                if owner and previous.get('photo_id'):j['manual_mappings'][owner['row']['id']]=previous['photo_id']
            j['manual_mappings'][row['id']]=pid;reconcile(e,j);event(e,j,'manual_mapping',row=row['id'],photo=pid,note=args.note)
        elif args.command=='apply':apply_decisions(e,j,json.loads(Path(args.decisions).read_text(encoding='utf-8-sig')))
        elif args.command=='decide':apply_decisions(e,j,{'job_id':j['id'],'revision':revision(j),'decisions':[{'id':args.item.upper(),'action':args.action,'note':args.note}]})
        elif args.command=='ask':
            value,_=await e.model_call(e.FOLLOWUP_PROMPT,context=json.dumps({'question':args.question,'findings':findings(j)},ensure_ascii=False));base.emit({'reply':value.get('reply','未得到答复')},args);return 0
        elif args.command=='finalize':
            pending=[f['id'] for f in findings(j) if unresolved(f)]
            if pending and not args.allow_unresolved:raise ValueError('仍有未解决项目：'+','.join(pending)+'。先人工判定；确需带问题导出时加--allow-unresolved')
            j['cli_status']='finalized';event(e,j,'finalized',unresolved=pending)
        s=export_reports(e,j,args,config,final=args.command=='finalize')
        s['review_mode']='conversation_only'
        dump(Path(s['output_dir'])/'summary.json',s)
        e.save_job(j);base.emit(s,args)
        return 2 if s['pending_count'] else 0


def parser():
    p=argparse.ArgumentParser(description='核验CLI 2：基线比较→实物核验→人工审核→两份报告')
    p.add_argument('--version',action='version',version=VERSION)
    sub=p.add_subparsers(dest='command',required=True)
    for name in ('run','resume','review','apply','decide','map','export','finalize','ask','doctor'):
        s=sub.add_parser(name);s.add_argument('--config',default=str(HERE/'config.yml'));s.add_argument('--json',action='store_true')
        s.add_argument('--output');s.add_argument('--sheets',default='all',choices=['all','main','main,position','main,baseline','main,position,baseline']);s.add_argument('--inspector');s.add_argument('--template')
        if name=='run':
            s.add_argument('--reference');s.add_argument('--baseline');s.add_argument('--bundle');s.add_argument('--photos',required=True)
            s.add_argument('--scope',choices=['parts','all','position'],default='parts')
            s.add_argument('--order')
        elif name!='doctor':s.add_argument('--job',required=True)
        if name=='resume':s.add_argument('--retry-failed',action='store_true')
        if name in ('review','decide'):s.add_argument('--item',required=True)
        if name=='decide':s.add_argument('--action',choices=sorted(DECISIONS),required=True);s.add_argument('--note',required=True)
        if name=='apply':s.add_argument('--decisions',required=True)
        if name=='map':s.add_argument('--row',required=True);s.add_argument('--photo',required=True);s.add_argument('--note',required=True);s.add_argument('--swap',action='store_true')
        if name=='finalize':s.add_argument('--allow-unresolved',action='store_true')
        if name=='ask':s.add_argument('--question',required=True)
        if name=='doctor':s.add_argument('--check-model',action='store_true')
    return p


def main():
    args=parser().parse_args()
    try:return asyncio.run(dispatch(args))
    except KeyboardInterrupt:base.progress('已中止，可用resume续跑；已发请求的服务器端取消行为取决于服务端。');return 130
    except Exception as exc:
        message=str(exc)
        for k in ('MODEL_API_KEY','DEEPSEEK_API_KEY'):
            secret=os.environ.get(k,'')
            if secret:message=message.replace(secret,'[已隐藏]')
        if args.json:print(json.dumps({'status':'error','error':message},ensure_ascii=False))
        else:base.progress('错误：'+message)
        return 1


if __name__=='__main__':sys.exit(main())
