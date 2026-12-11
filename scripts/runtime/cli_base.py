#!/usr/bin/env python3
"""Run the inspection workflow locally, using only the configured model endpoint."""
import argparse
import asyncio
from contextlib import contextmanager
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import sys
import time
from urllib.parse import urlsplit

VERSION='1.0.0'
HERE=Path(__file__).resolve().parent
SCOPE={'parts':'元器件及PCB','all':'元器件及PCB＋位置图','position':'仅位置图'}


def progress(text):
    print(text,file=sys.stderr,flush=True)


def read_config(path):
    import yaml
    path=Path(path).expanduser().resolve()
    if not path.is_file():raise ValueError('找不到配置文件。先将config.example.yml复制为config.yml并填写模型地址及名称。')
    config=yaml.safe_load(path.read_text(encoding='utf-8-sig'))
    if not isinstance(config,dict) or config.get('version')!=1:raise ValueError('配置version必须为1')
    if not isinstance(config.get('model'),dict) or not isinstance(config.get('runtime',{}),dict):raise ValueError('model/runtime配置必须为对象')
    model=config['model'];runtime=config.setdefault('runtime',{})
    url=str(model.get('base_url','')).rstrip('/')
    parsed=urlsplit(url)
    if parsed.scheme not in ('http','https') or not parsed.hostname or parsed.username or parsed.password or parsed.query:
        raise ValueError('模型base_url必须是无内嵌账号、密码及查询参数的HTTP(S)地址')
    if not str(model.get('name','')).strip():raise ValueError('需要填写实际模型名称')
    mapping={'base_url':'MODEL_BASE_URL','name':'MODEL_NAME','context_tokens':'MODEL_CONTEXT_TOKENS',
             'output_tokens':'MODEL_OUTPUT_TOKENS','timeout':'MODEL_TIMEOUT','max_images':'MODEL_MAX_IMAGES',
             'max_payload_mb':'MODEL_MAX_PAYLOAD_MB','image_token_estimate':'MODEL_IMAGE_TOKEN_ESTIMATE'}
    positive={'context_tokens':1000000,'output_tokens':8192,'timeout':300,'max_payload_mb':64,'image_token_estimate':32768}
    for key,default in positive.items():
        value=model.get(key,default)
        if isinstance(value,bool) or not isinstance(value,(int,float)) or value<=0:raise ValueError(key+'必须是正数')
        if key!='timeout' and int(value)!=value:raise ValueError(key+'必须是整数')
        model[key]=value
    cap=model.setdefault('max_images',0)
    if isinstance(cap,bool) or not isinstance(cap,int) or cap<0:raise ValueError('max_images必须为非负整数，0表示不设固定张数上限')
    for key,env in mapping.items():
        if key in model:os.environ[env]=str(model[key])
    key_env=str(model.get('api_key_env','DEEPSEEK_API_KEY'))
    os.environ['MODEL_API_KEY']=os.environ.get(key_env,'')
    for key,default in [('data_dir','jobs'),('output_dir','reports'),('prompts_dir','prompts')]:
        value=Path(str(runtime.get(key,default))).expanduser()
        runtime[key]=str((path.parent/value).resolve() if not value.is_absolute() else value.resolve())
    templates=config.setdefault('templates',{})
    if not isinstance(templates,dict):raise ValueError('templates配置必须为对象')
    for key,default in [('report','templates/通用检验报告模板.xlsx'),('pcb_reference','templates/PCB版本信息库.xlsx')]:
        value=Path(str(templates.get(key,default))).expanduser()
        templates[key]=str((path.parent/value).resolve() if not value.is_absolute() else value.resolve())
    for key,env,default in [('max_upload_mb','MAX_UPLOAD_MB',200),('max_unpack_mb','MAX_UNPACK_MB',1000),('max_archive_entries','MAX_ARCHIVE_ENTRIES',5000)]:
        value=runtime.get(key,default)
        if not isinstance(value,int) or isinstance(value,bool) or value<=0:raise ValueError(key+'必须为正整数')
        os.environ[env]=str(value)
    os.environ['DATA_DIR']=runtime['data_dir'];os.environ['PUBLIC_BASE_URL']=''
    config['_path']=str(path)
    return config


def load_engine(config):
    import inspection_engine as engine
    engine.ROOT=Path(config['runtime']['data_dir']);engine.ROOT.mkdir(parents=True,exist_ok=True)
    engine.BASE=os.environ['MODEL_BASE_URL'];engine.MODEL=os.environ['MODEL_NAME'];engine.TIMEOUT=float(os.environ['MODEL_TIMEOUT'])
    digest=hashlib.sha256()
    for name in ('READ_PROMPT','INVENTORY_PROMPT','POSITION_PROMPT','FOLLOWUP_PROMPT','PCB_REVIEW_APPEND'):
        path=Path(config['runtime']['prompts_dir'])/(name+'.txt')
        if not path.is_file():raise ValueError('缺少提示词文件：'+str(path))
        value=path.read_text(encoding='utf-8-sig').strip()
        if not value:raise ValueError('提示词文件为空：'+path.name)
        setattr(engine,name,value);digest.update(name.encode());digest.update(value.encode())
    profile=dict(model={k:v for k,v in config['model'].items() if k!='api_key_env'},prompt_sha256=digest.hexdigest())
    profile['sha256']=hashlib.sha256(json.dumps(profile,sort_keys=True).encode()).hexdigest()
    return engine,profile


class InputFile:
    def __init__(self,path):
        self.path=Path(path).expanduser().resolve();self.filename=self.path.name;self.stream=None
    async def read(self,size):return self.stream.read(size)
    def __enter__(self):self.stream=self.path.open('rb');return self
    def __exit__(self,*args):self.stream.close()


def load_job(engine,value):
    path=Path(value).expanduser().resolve()
    if path.is_dir():path=path/'job.json'
    job=json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(job,dict) or not re.fullmatch('[a-f0-9]{32}',str(job.get('id',''))):raise ValueError('任务文件无效')
    directory=path.parent
    for photo in job['photos']+job['reference_images']:
        image=(directory/Path(photo['path'].replace('\\','/')).name).resolve()
        if not image.is_file():raise ValueError('任务照片文件缺失：'+image.name+'；复制任务时需复制整个目录')
        if hashlib.sha256(image.read_bytes()).hexdigest()!=photo['digest']:raise ValueError('任务照片内容已改变，不能复用旧识别：'+image.name)
        photo['path']=str(image)
    job['dir']=str(directory);job['public_base']=''
    engine.JOBS[job['id']]=job
    return job


@contextmanager
def job_lock(job):
    path=Path(job['dir'])/'cli.lock'
    try:
        stream=path.open('x',encoding='utf-8')
    except FileExistsError:raise ValueError('该任务已有CLI操作或上次异常留下锁。确认没有运行进程后删除任务目录中的cli.lock再续跑。') from None
    try:
        with stream:stream.write(json.dumps({'pid':os.getpid(),'time':time.time()}))
        yield
    finally:path.unlink(missing_ok=True)


def events(engine,job,stage,**details):
    job.setdefault('cli_events',[]).append(dict(time=time.time(),stage=stage,**details))
    engine.save_job(job)


def pair_signature(pairs):
    return json.dumps({gid:{side:(p[side]['id'],p[side]['digest']) if p.get(side) else None
                           for side in ('reference','actual')} for gid,p in pairs.items()},sort_keys=True)


async def execute(engine,job,retry_failed=False):
    task=engine.Task(job_id=job['id'])
    job['cli_status']='running';events(engine,job,'running')
    scan=job['photos']+(job['reference_images'] if job['scope']!='元器件及PCB' else [])
    for i,photo in enumerate(scan,1):
        reads=job['readings'].get(photo['id'],[])
        if retry_failed and reads and all(r.get('error') for r in reads):
            job.setdefault('previous_readings',[]).append({'photo_id':photo['id'],'reads':job['readings'].pop(photo['id']),'time':time.time()})
        progress(f"首轮识别 {i}/{len(scan)}：{photo['id']} {photo['name']}")
        await engine.read_photo(engine.Task(job_id=job['id'],photo_id=photo['id']))
        events(engine,job,'first_read',photo_id=photo['id'])
    plan=engine.rotation_plan(task)
    for i,item in enumerate(plan['tasks'],1):
        progress(f"方向复查 {i}/{len(plan['tasks'])}：{item['photo_id']}")
        prior_reads=job['readings'].get(item['photo_id'],[])
        if item['photo_id'] in job.get('rotations',{}) and not (retry_failed and any(r.get('error') for r in prior_reads)):
            progress('复用已完成的方向复查：'+item['photo_id'])
            continue
        if retry_failed:
            reads=job['readings'][item['photo_id']]
            job['readings'][item['photo_id']]=[r for r in reads if not(r.get('error') and r.get('angle') in (90,180,270))]
        await engine.rotate_review(engine.Task(**item));events(engine,job,'rotation',photo_id=item['photo_id'])
    progress('检查整批照片对应关系')
    before=pair_signature(job.get('pairs',{}))
    plan=engine.reconcile(task)
    if before!=pair_signature(job.get('pairs',{})):job['position_results']={}
    for i,item in enumerate(plan['tasks'],1):
        progress(f"位置图对比 {i}/{len(plan['tasks'])}：{item['pair_id']}")
        if retry_failed and job['position_results'].get(item['pair_id'],{}).get('error'):
            job['position_results'].pop(item['pair_id'],None)
        await engine.position(engine.Task(**item));events(engine,job,'position',pair_id=item['pair_id'])
    job['cli_status']='complete';events(engine,job,'complete')


def export(engine,job,args,config):
    import openpyxl
    report=engine.report(engine.Task(job_id=job['id']))
    destination=(Path(args.output).expanduser().resolve() if getattr(args,'output',None)
                 else Path(config['runtime']['output_dir'])/job['id'])
    destination.mkdir(parents=True,exist_ok=True)
    source=Path(job['dir'])
    for name in ('report.md','report.xlsx','audit.json'):
        target=destination/name
        if target.resolve()!=(source/name).resolve():shutil.copy2(source/name,target)
    sheets=getattr(args,'sheets','all')
    if sheets!='all':
        workbook=openpyxl.load_workbook(destination/'report.xlsx')
        names={'main':'主要元器件清单检验报告','position':'位置图对比'}
        chosen={names[x] for x in sheets.split(',') if x in names}
        if not chosen or not chosen.intersection(workbook.sheetnames):raise ValueError('请求的Sheet不存在；请核对核验范围与--sheets参数')
        for sheet in list(workbook):
            if sheet.title not in chosen:workbook.remove(sheet)
        workbook.save(destination/'report.xlsx')
    pending=int(report['pending_count'])
    missing_positions=job['scope']!='元器件及PCB' and not job.get('pairs')
    used_positions={p.get('actual',{}).get('id') for p in job.get('pairs',{}).values() if p.get('actual')}
    extra=[p['id'] for p in job.get('unmatched',[]) if p['id'] not in used_positions]
    summary={'job_id':job['id'],'job_file':str(source/'job.json'),'output_dir':str(destination),
             'pending_count':pending,'position_task_missing':missing_positions,'unmatched_photo_ids':extra,
             'status':'needs_review' if pending or missing_positions or extra else 'complete',
             'files':{name:str(destination/name) for name in ('report.md','report.xlsx','audit.json')}}
    (destination/'summary.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2),encoding='utf-8')
    return summary


def emit(value,args):
    if getattr(args,'json',False):print(json.dumps(value,ensure_ascii=False))
    elif 'reply' in value:print(value['reply'])
    else:
        print('状态：'+value.get('status','ok'))
        for key,label in [('job_file','任务文件'),('output_dir','报告目录')]:
            if key in value:print(label+'：'+value[key])
        if 'pending_count' in value:print('待复核项目数：'+str(value['pending_count']))


async def dispatch(args):
    config=read_config(args.config)
    if args.command=='doctor':
        missing=[m for m in ('httpx','PIL','fitz','openpyxl','yaml') if importlib.util.find_spec(m) is None]
        if missing:raise ValueError('缺少依赖：'+', '.join(missing))
    engine,profile=load_engine(config)
    if args.command=='doctor':
        if args.check_model:
            # An explicit opt-in only. Offline doctor never makes requests.
            response,_=await engine.model_call('只输出JSON对象：{"ok":true}。',context='连通性测试。')
            if response.get('ok') is not True:raise ValueError('模型未返回有效测试结果')
        emit({'status':'ok','offline':not args.check_model,'message':'仅检查配置和依赖；不代表图片能力或准确率已验证'},args)
        return 0
    job=None
    try:
        if args.command=='run':
            for path in (args.reference,args.photos):
                if not Path(path).expanduser().is_file():raise ValueError('输入文件不存在：'+path)
            progress('解析两个输入文件，提取清单和图片')
            with InputFile(args.reference) as ref,InputFile(args.photos) as actual:
                manifest=await engine.prepare(ref,actual,SCOPE[args.scope],'CLI核验')
            job=engine.get_job(manifest['job_id']);job['cli_profile']=profile
            events(engine,job,'prepared',reference_name=Path(args.reference).name,actual_name=Path(args.photos).name)
            progress('任务文件：'+str(Path(job['dir'])/'job.json'))
        else:job=load_job(engine,args.job)
        with job_lock(job):
            if args.command=='resume' and job.get('cli_profile',{}).get('sha256') not in (None,profile['sha256']):
                raise ValueError('模型配置或提示词已变化；请新建任务避免混用缓存，或使用review逐张复查并保留修改历史。')
            if args.command in ('run','resume'):
                await execute(engine,job,getattr(args,'retry_failed',False))
            elif args.command=='review':
                pid=args.photo.upper()
                if not re.fullmatch(r'P\d+',pid):raise ValueError('--photo应为P003形式的实物照片编号')
                job.setdefault('cli_profile_history',[]).append({'time':time.time(),'profile':profile,'photo_id':pid})
                progress('重新识别并复查 '+pid)
                await engine.followup(engine.Followup(job_id=job['id'],query='复查 '+pid))
                events(engine,job,'review',photo_id=pid)
            elif args.command=='confirm':
                rid=args.row.upper()
                if not re.fullmatch(r'R\d+',rid):raise ValueError('--row应为R003形式的清单项目编号')
                await engine.followup(engine.Followup(job_id=job['id'],query='确认 '+rid+' 合格'))
                job['manual_confirmations'][rid]['note']=args.note
                events(engine,job,'manual_confirmation',row_id=rid,note=args.note)
            elif args.command=='ask':
                # Questions must never invoke the mutation command parser.
                context=json.dumps({'question':args.question,'results':job.get('results',[]),
                                    'corrections':job.get('corrections',[]),'position_results':job['position_results'],
                                    'warnings':job['warnings']},ensure_ascii=False)
                answer,_=await engine.model_call(engine.FOLLOWUP_PROMPT,context=context)
                emit({'job_id':job['id'],'reply':answer.get('reply','未获得有效答复')},args);return 0
            summary=export(engine,job,args,config);emit(summary,args)
            return 2 if summary['status']=='needs_review' else 0
    finally:
        if job is not None:
            if job.get('cli_status')=='running':job['cli_status']='stopped'
            engine.save_job(job)


def parser():
    p=argparse.ArgumentParser(description='元器件照片核验CLI：无需Dify或网页服务')
    p.add_argument('--version',action='version',version=VERSION)
    sub=p.add_subparsers(dest='command',required=True)
    for command,helptext in [('run','新建并执行两文件核验'),('resume','从任务检查点续跑'),('review','重新复查指定实物照片'),('confirm','人工确认指定清单项目合格'),('ask','根据已有记录解释问题，不修改结论'),('export','重新导出已有任务'),('doctor','配置和依赖检查，默认不联网')]:
        s=sub.add_parser(command,help=helptext)
        s.add_argument('--config',default=str(HERE/'config.yml'),help='YAML配置文件，默认程序目录config.yml')
        s.add_argument('--json',action='store_true',help='标准输出仅返回JSON；进度在标准错误')
        if command=='run':
            s.add_argument('--reference',required=True,help='清单/模板/参考位置图文件')
            s.add_argument('--photos',required=True,help='实物照片ZIP/PDF/DOCX或单张图片')
            s.add_argument('--scope',choices=list(SCOPE),default='parts')
        elif command!='doctor':s.add_argument('--job',required=True,help='job.json路径或其目录')
        if command in ('run','resume','review','confirm','export'):
            s.add_argument('--output',help='报告输出目录，默认reports/任务编号')
            s.add_argument('--sheets',choices=['all','main','position','main,position'],default='all')
        if command=='resume':s.add_argument('--retry-failed',action='store_true',help='重试失败请求，保留此前错误记录')
        if command=='review':s.add_argument('--photo',required=True)
        if command=='confirm':
            s.add_argument('--row',required=True);s.add_argument('--note',required=True,help='人工复核依据/备注')
        if command=='ask':s.add_argument('--question',required=True)
        if command=='doctor':s.add_argument('--check-model',action='store_true',help='明确发起一次文本模型连通性请求，不验证视觉准确率')
    return p


def main():
    args=parser().parse_args()
    try:return asyncio.run(dispatch(args))
    except KeyboardInterrupt:
        progress('已停止；已保存的job.json可用于resume。首次清单提取尚未完成时需重新run。');return 130
    except Exception as exc:
        error=str(exc)
        for key in ('MODEL_API_KEY','DEEPSEEK_API_KEY'):
            value=os.getenv(key,'')
            if value:error=error.replace(value,'[已隐藏]')
        if getattr(args,'json',False):print(json.dumps({'status':'error','error':error},ensure_ascii=False))
        else:progress('错误：'+error)
        return 1


if __name__=='__main__':sys.exit(main())
