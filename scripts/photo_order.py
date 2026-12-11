"""Capture input order. Filenames identify files, never component identities."""
import hashlib
import importlib.util
import json
import os
import re
from pathlib import Path

EXTENSIONS={'.png','.jpg','.jpeg','.bmp','.webp','.tif','.tiff'}

def _key(path):return os.path.normcase(str(Path(path).resolve()))

def _natural_key(value):
    return tuple((0,int(part)) if part.isdigit() else (1,part.lower()) for part in re.split(r'(\d+)',str(value)))

def _opaque_name(path):
    stem=Path(path).stem.lower()
    compact=re.sub(r'[^0-9a-f]','',stem)
    return bool(re.fullmatch(r'[0-9a-f]{24,}',compact) or re.fullmatch(r'[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}',stem))

def directory_files(root):
    root=Path(root).resolve();result=[]
    def walk(folder):
        with os.scandir(folder) as items:
            for item in items:
                if item.is_symlink():continue
                if item.is_dir(follow_symlinks=False):walk(Path(item.path))
                elif Path(item.name).suffix.lower() in EXTENSIONS:result.append(Path(item.path).resolve())
    walk(root)
    # os.scandir order is a filesystem implementation detail and may differ
    # from the filename order visible to the user.  Use a stable numeric-aware
    # relative-path order whenever an Explorer view is unavailable.
    result.sort(key=lambda p:_natural_key(p.relative_to(root).as_posix()))
    return result

def explorer_files(root):
    """Read IFolderView by its view indices, without screen recognition."""
    if os.name!='nt':return None
    import pythoncom
    import win32com.client
    from win32com.shell import shell,shellcon
    pythoncom.CoInitialize()
    try:
        windows=win32com.client.Dispatch('Shell.Application').Windows()
        for window in windows:
            try:
                if _key(window.Document.Folder.Self.Path)!=_key(root):continue
                provider=window._oleobj_.QueryInterface(pythoncom.IID_IServiceProvider)
                browser=provider.QueryService(pythoncom.MakeIID('{4C96BE40-915C-11CF-99D3-00AA004AE837}'),shell.IID_IShellBrowser)
                view=browser.QueryActiveShellView().QueryInterface(shell.IID_IFolderView)
                folder=view.GetFolder(shell.IID_IShellFolder)
                result=[]
                for i in range(view.ItemCount(shellcon.SVGIO_ALLVIEW)):
                    p=Path(folder.GetDisplayNameOf(view.Item(i),shellcon.SHGDN_FORPARSING))
                    if p.is_file() and p.suffix.lower() in EXTENSIONS:result.append(p.resolve())
                return result
            except Exception:continue
    finally:pythoncom.CoUninitialize()
    return None

def capture(root,order_file=None):
    root=Path(root).expanduser().resolve();all_files=directory_files(root)
    if not all_files:raise ValueError('照片文件夹没有可读取的图片')
    warnings=[]
    if order_file:
        value=json.loads(Path(order_file).read_text(encoding='utf-8-sig'))
        values=value.get('files',value.get('order',[])) if isinstance(value,dict) else value
        paths=[]
        for value in values:
            p=(root/str(value)).resolve()
            if root!=p and root not in p.parents:raise ValueError('顺序清单路径超出照片文件夹')
            paths.append(p)
        if len(paths)!=len(set(map(_key,paths))) or set(map(_key,paths))!=set(map(_key,all_files)):
            raise ValueError('顺序清单与文件夹中的全部照片不一致，未截断')
        return paths,{'source':'explicit_order_manifest','warnings':warnings}
    if os.name=='nt' and (importlib.util.find_spec('pythoncom') is None or importlib.util.find_spec('win32com') is None):
        raise ValueError('当前Python环境缺少pywin32，无法读取资源管理器IFolderView当前视图顺序。请先使用Skill独立环境安装scripts/runtime/requirements.txt，或改用保序ZIP/显式顺序清单；禁止退回猜测排序')
    try:visible=explorer_files(root)
    except Exception:visible=None
    if visible and set(map(_key,visible))==set(map(_key,all_files)):
        return visible,{'source':'explorer_view','warnings':warnings}
    opaque='；且文件名大多为随机哈希/UUID，按名称排序会直接洗牌' if sum(_opaque_name(p) for p in all_files)>=max(2,(len(all_files)*4+4)//5) else ''
    raise ValueError('未取得照片文件夹在资源管理器中的完整当前视图顺序'+opaque+'。文件夹本身不保存显示顺序，不能以文件系统枚举、名称、时间或模型猜测代替。请保持该文件夹在资源管理器中打开并按目标顺序显示，或提供保留条目顺序的ZIP/顺序清单后重试')

def fingerprint(root,entries):
    root=Path(root).resolve();paths=[(root/name).resolve() for name in entries]
    if any(root not in p.parents for p in paths):raise ValueError('照片路径超出输入目录')
    if set(map(_key,paths))!=set(map(_key,directory_files(root))):raise ValueError('照片目录的文件集合已改变')
    values=[(p.relative_to(root).as_posix(),hashlib.sha256(p.read_bytes()).hexdigest()) for p in paths]
    return hashlib.sha256(json.dumps(values,ensure_ascii=False,separators=(',',':')).encode()).hexdigest()

def unpack_directory(engine,root,destination,order_file=None):
    root=Path(root).resolve();paths,order=capture(root,order_file)
    images=[]
    for index,p in enumerate(paths,1):
        image=engine.image_file(p.read_bytes(),destination,p.relative_to(root).as_posix())
        image.update(input_index=index,source_path=str(p));images.append(image)
    entries=[p.relative_to(root).as_posix() for p in paths]
    return {'name':root.name,'sha256':fingerprint(root,entries),'text':'','images':images,
            'warnings':order['warnings'],'source_path':str(root),'is_directory':True,
            'source_entries':entries,'photo_order':order}

def _norm(value):return re.sub(r'[^0-9a-z]+','',str(value or '').lower())

def _expected_model(row):
    fields=row.get('fields',{}) if isinstance(row.get('fields'),dict) else {}
    value=fields.get('型号') or row.get('model') or ''
    return _norm(re.split(r'[；;，,]\s*(?:生产厂商|厂家|规格|品牌|封装)',str(value),maxsplit=1)[0])

def _row_key(row,index):
    value=str(row.get('no','')).strip()
    match=re.search(r'\d+',value)
    return (int(match.group()) if match else 10**9,_natural_key(value),index)

def _ordered_rows(inventory,kind):
    values=[(row,index) for index,row in enumerate(inventory) if row.get('kind')==kind and not row.get('unused')]
    return [row for row,index in sorted(values,key=lambda pair:_row_key(pair[0],pair[1]))]

def _passive_reuse(rows,photos,read_by_id,confirmed):
    """Confirm the sole missing photo as resistor/capacitor reuse using a later readable anchor."""
    if len(rows)!=len(photos)+1:return None
    names=[str(row.get('name','')).strip() for row in rows]
    pair=next((i for i in range(len(rows)-1) if {names[i],names[i+1]}=={'片式电阻','片式电容'}),None)
    if pair is None:return None
    pair_ids={rows[pair]['id'],rows[pair+1]['id']}
    def confirmed_ids(value):
        if isinstance(value,list):return value
        if isinstance(value,dict):return value.get('item_ids',[])
        return []
    manual=any(set(confirmed_ids(value))==pair_ids for value in confirmed)
    anchor=''
    if not manual:
        for row_index in range(pair+2,len(rows)):
            photo_index=row_index-1
            if photo_index>=len(photos):break
            expected=_expected_model(rows[row_index]);observed=_norm(read_by_id.get(photos[photo_index]['id'],{}).get('observed',''))
            if expected and len(expected)>=3 and expected in observed:
                anchor=rows[row_index]['id'];break
    if not manual and not anchor:return None
    return {'pair_index':pair,'basis':('用户自然语言确认片式电阻与片式电容共用照片' if manual else f'后续清晰型号锚点{anchor}确认共图后的整体顺序')}

def sequence_pairs(inventory,reads,images,shared_confirmations=None):
    roles={r['image_id']:r['role'] for r in reads};result=[]
    read_by_id={r['image_id']:r for r in reads};shared_confirmations=shared_confirmations or []
    # Component close-ups are usually photographs of a PCB area, so model
    # classification cannot safely split component and PCB blocks.  Preserve
    # the single input sequence and split it only by authoritative inventory
    # counts.  Role classification is used solely to remove optional position
    # images from this sequence.
    actual=[p for p in images if p['document']=='actual' and roles.get(p['id'])!='position']
    component_rows=_ordered_rows(inventory,'component');pcb_rows=_ordered_rows(inventory,'pcb')
    expected=len(component_rows)+len(pcb_rows)
    reuse_count=expected-1
    if len(actual)==expected:
        component_photos=actual[:len(component_rows)];pcb_photos=actual[len(component_rows):]
    elif len(actual)==reuse_count:
        component_photos=actual[:max(0,len(component_rows)-1)];pcb_photos=actual[max(0,len(component_rows)-1):]
    else:
        raise ValueError(f'实物照片数量{len(actual)}与清单结构不符：元器件{len(component_rows)}项、PCB{len(pcb_rows)}项；不能按内容分类后强行重排')
    for kind,rows,photos in (('component',component_rows,component_photos),('pcb',pcb_rows,pcb_photos)):
        reuse=_passive_reuse(rows,photos,read_by_id,shared_confirmations) if kind=='component' and len(actual)==reuse_count else None
        if kind=='component' and len(actual)==reuse_count and reuse is None:
            raise ValueError('照片总数少一张，但片式电阻/片式电容共用关系没有被用户确认或后续清晰型号锚点验证；停止自动对应')
        for i,row in enumerate(rows):
            photo_index=i
            method='classified_input_sequence';basis=''
            if reuse:
                pair=reuse['pair_index']
                if i==pair+1:photo_index=pair
                elif i>pair+1:photo_index=i-1
                if i>=pair:
                    method='sequence_with_verified_passive_photo_reuse';basis=reuse['basis']
            result.append({'item_id':row['id'],'photo_id':photos[photo_index]['id'] if photo_index<len(photos) else '',
                           'method':method if reuse else 'inventory_count_sequence_block','sequence_index':i+1,'shared_photo_basis':basis})
    return result
