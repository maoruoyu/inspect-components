"""Common-template output shared by the conversation and existing CLI paths."""
import copy
from datetime import datetime, timedelta, timezone
import hashlib
import io
import json
import math
from pathlib import Path
import re

TEMPLATE=Path(__file__).resolve().parent.parent/'assets/通用检验报告模板.xlsx'
LABELS={'pass':'合格','different':'不合格','uncertain':'待复核','missing':'缺少资料',
        'error':'执行失败','recorded':'仅记录实物版本','unused':'/','not_run':'未执行'}

def safe(v):
    v=str(v if v is not None else '')
    return "'"+v if v.startswith(('=','+','-','@')) else v

def today():return datetime.now(timezone(timedelta(hours=8))).strftime('%Y%m%d')

def report_filename(inspector='',date=None,source_name=''):
    name=re.sub(r'[\\/:*?"<>|\x00-\x1f]','_',str(inspector or '')).strip(' .')[:60]
    stamp=date or today()
    if not re.fullmatch(r'\d{8}',stamp):raise ValueError('报告日期必须为YYYYMMDD')
    source=Path(str(source_name or '')).stem
    marker='主要元器件清单'
    prefix=source[:source.index(marker)+len(marker)] if marker in source else marker
    prefix=re.sub(r'[\\/:*?"<>|\x00-\x1f]','_',prefix).strip(' .') or marker
    return prefix+'检验报告'+('-'+name if name else '')+'-'+stamp+'.xlsx'

def source_template(value=None):
    p=Path(value).expanduser().resolve() if value else TEMPLATE
    if not p.is_file():raise ValueError('找不到通用检验报告模板：'+str(p))
    return p

def template_sheet_names(include_positions=False,template=None):
    import openpyxl
    wb=openpyxl.load_workbook(source_template(template),read_only=True)
    try:names=list(wb.sheetnames)+['本次核验记录']
    finally:wb.close()
    if include_positions:names.append('元器件位置图对比')
    return names

def native_items(manifest,data):
    images={i['id']:i for i in manifest['images']};inv={r['id']:r for r in data['inventory']};result=[];numbers={'component':0,'pcb':0}
    order={row['id']:index for index,row in enumerate(sorted(data['inventory'],key=lambda r:(0 if r.get('kind')=='component' else 1,int(re.search(r'\d+',str(r.get('no','999999'))).group()) if re.search(r'\d+',str(r.get('no',''))) else 999999)))}
    findings=sorted(data['findings'],key=lambda f:order.get(f.get('item_id'),10**9))
    for f in findings:
        if f['category'] not in ('actual','pcb'):continue
        r=inv[f['item_id']];human=f.get('human',{});status=human.get('status') or f['status']
        numbers[r['kind']]+=1
        evidence=f.get('evidence',[])
        pid=f.get('primary_image_id') or next((e['image_id'] for e in evidence if images[e['image_id']]['document']=='actual'),None)
        actual=f.get('observed') or '\n'.join(e['quote'] for e in evidence)
        if r['kind']=='pcb':actual=f.get('actual_version') or (actual.get('version','') if isinstance(actual,dict) else actual)
        if isinstance(actual,(dict,list)):actual=json.dumps(actual,ensure_ascii=False)
        expected=r.get('fields',{}).get('型号') or r.get('model','')
        expected=re.split(r'[；;，,]\s*(?:生产厂商|厂家|规格|品牌|封装)',str(expected),maxsplit=1)[0]
        expected=re.sub(r'^\s*型号\s*[：:]?\s*','',expected).strip()
        reason=f['reason']+('；人工依据：'+human['note'] if human else '')
        result.append({'id':f['id'],'kind':r['kind'],'no':r.get('no') or str(numbers[r['kind']]),'name':r.get('name',''),
                       'expected':expected,'actual':actual,'status':status,'reason':reason,
                       'image':images[pid]['path'] if pid else '', 'rotation':f.get('rotation_clockwise',0)})
    return result

def cli_items(j,fs):
    result=[]
    for f in fs:
        if f['category']!='actual':continue
        r=f['expected'];obs=f.get('observed',{});d=f.get('decision',{});action=d.get('action')
        status={'pass':'pass','fail':'different','pending':'uncertain'}.get(action,f['status'])
        observed=obs.get('version','') if r['kind']=='pcb' else ', '.join(obs.get('models',[]))
        model=re.split(r'[；;，,]\s*(?:生产厂商|厂家|规格|品牌|封装)',str(r.get('model','')),maxsplit=1)[0]
        model=re.sub(r'^\s*型号\s*[：:]?\s*','',model).strip()
        result.append({'id':f['id'],'kind':r['kind'],'no':r.get('no',''),'name':r.get('name',''),
                       'expected':model,'actual':observed,'status':status,
                       'reason':f.get('reason','')+'；'+str(f.get('evidence',''))+('；人工依据：'+d.get('note','') if d else ''),
                       'image':(f.get('actual_image') or {}).get('path',''),'rotation':obs.get('angle',0)})
    return result

def _write_template_report_legacy(destination,items,meta=None,inspector='',phase='',template=None,selected_sheets=None,positions=None):
    import openpyxl
    from openpyxl.styles import Font, Alignment
    from openpyxl.drawing.image import Image as XLImage
    from openpyxl.drawing.spreadsheet_drawing import OneCellAnchor, AnchorMarker
    try:
        from openpyxl.drawing.xdr import XDRPositiveSize2D
    except ImportError:  # openpyxl 2.x compatibility
        from openpyxl.drawing.spreadsheet_drawing import PositiveSize2D as XDRPositiveSize2D
    from PIL import Image, ImageOps
    meta=meta or {};template_path=source_template(template);wb=openpyxl.load_workbook(template_path)
    from template_manager import inspect_report_template
    layout=inspect_report_template(template_path)['layout']
    source=wb[layout['main_sheet']];idx=wb.index(source)
    ws=wb.create_sheet('_本次报告',idx);ws.sheet_view.zoomScale=source.sheet_view.zoomScale
    for key,dim in source.column_dimensions.items():ws.column_dimensions[key]=copy.copy(dim)
    for key in ('sheet_properties','sheet_format','page_margins','page_setup','print_options'):
        setattr(ws,key,copy.copy(getattr(source,key)))
    headers={};entries={'component':[],'pcb':[]};kind='component';pcb_title=None
    for cells in source:
        values=[str(c.value or '').strip() for c in cells]
        if any('PCB版本' in v for v in values):kind='pcb';pcb_title=cells[0].row;continue
        if '序号' in values and ('元器件名称' in values or 'PCB板' in values):headers[kind]=cells[0].row;continue
        if str(cells[0].value or '').isdigit():entries[kind].append(cells[0].row)
    if set(headers)!={'component','pcb'} or not pcb_title:raise ValueError('通用模板缺少元器件或PCB区段')
    if any(c.data_type=='f' for row in source for c in row):raise ValueError('主报告模板含公式，不能自动重排')
    rowmap={};records=[]
    def copyrow(old,new):
        rowmap[old]=new;ws.row_dimensions[new]=copy.copy(source.row_dimensions[old]);ws.row_dimensions[new].index=new
        for col in range(1,7):
            a=source.cell(old,col);b=ws.cell(new,col);b.value=a.value;b._style=copy.copy(a._style)
            if a.comment:b.comment=copy.copy(a.comment)
    first=headers['component']
    for r in range(1,first+1):copyrow(r,r)
    components=[r for r in items if r['kind']=='component'];pcbs=[r for r in items if r['kind']=='pcb']
    for i,row in enumerate(components):
        dest=first+1+i;copyrow(entries['component'][min(i,len(entries['component'])-1)],dest);records.append((row,dest))
    section=first+1+len(components);copyrow(pcb_title,section);copyrow(headers['pcb'],section+1)
    for i,row in enumerate(pcbs):
        dest=section+2+i;copyrow(entries['pcb'][min(i,len(entries['pcb'])-1)],dest);records.append((row,dest))
    tail_start=(entries['pcb'][-1]+1) if entries['pcb'] else headers['pcb']+1
    newtail=section+2+len(pcbs)
    for r in range(tail_start,source.max_row+1):copyrow(r,newtail+r-tail_start)
    for merge in source.merged_cells.ranges:
        if merge.min_row in rowmap and merge.max_row in rowmap:
            ws.merge_cells(start_row=rowmap[merge.min_row],end_row=rowmap[merge.max_row],start_column=merge.min_col,end_column=merge.max_col)
    for row in ws:
        for cell in row:
            if isinstance(cell.value,str):
                for prefix,key in [('样品名称','sample_name'),('样品型号','model'),('单位名称','supplier')]:
                    if cell.value.startswith(prefix):cell.value=prefix+'：'+safe(meta.get(key,''));break
    streams=[]
    for row,index in records:
        status=row['status'];color='000000' if status in ('pass','recorded','unused') else 'C00000'
        model=row.get('actual','') if row['kind']=='pcb' else row.get('expected','')
        values=[row.get('no',''),row['name'],model,LABELS[status],None,row.get('reason','')]
        for col,value in enumerate(values,1):
            c=ws.cell(index,col);c.value=safe(value) if value is not None else None
            preserved_font=copy.copy(c.font);preserved_font.color=color;c.font=preserved_font
            c.alignment=Alignment(vertical='center',wrap_text=True);c.comment=None
        import unicodedata
        note_units=sum(2 if unicodedata.east_asian_width(char) in ('W','F') else 1 for char in str(values[5] or ''))
        note_lines=max(1,(note_units+25)//26)
        ws.row_dimensions[index].height=max(ws.row_dimensions[index].height or 20,min(320,note_lines*13+10))
        image_path=row.get('image','')
        if image_path:
            p=Path(image_path)
            if not p.is_absolute():p=Path(meta.get('job_dir',''))/p
            if not p.is_file():raise ValueError('报告照片不存在：'+str(p))
            with Image.open(p) as im:
                im=ImageOps.exif_transpose(im).convert('RGB')
                angle=int(row.get('rotation',0))%360
                if angle:
                    if angle not in (90,180,270):raise ValueError('只接受记录明确的90度倍数旋转')
                    im=im.rotate(-angle,expand=True)
                stream=io.BytesIO();im.save(stream,format='PNG');stream.seek(0);streams.append(stream)
            pic=XLImage(stream);scale=min(280/pic.width,220/pic.height,1)
            pic.width*=scale;pic.height*=scale
            cell_width=(ws.column_dimensions['E'].width or 45)*7+5
            height=max(50,(pic.height+12)*.75,min(320,note_lines*13))
            ws.row_dimensions[index].height=height;cell_height=height/.75
            pic.anchor=OneCellAnchor(_from=AnchorMarker(col=4,row=index-1,colOff=int(max(6,(cell_width-pic.width)/2)*9525),rowOff=int(max(6,(cell_height-pic.height)/2)*9525)),ext=XDRPositiveSize2D(int(pic.width*9525),int(pic.height*9525)))
            ws.add_image(pic)
    wb.remove(source);ws.title='主要元器件清单检验报告';ws.print_area=f'A1:F{ws.max_row}'
    ws.sheet_properties.pageSetUpPr.fitToPage=True;ws.page_setup.fitToWidth=1;ws.page_setup.fitToHeight=0
    log=wb.create_sheet('本次核验记录');log.append(['报告阶段',phase]);log.append(['检验人',inspector or '未填写']);log.append(['日期',today()])
    log.append(['说明','未完成二次审核或未决项目保留当前判定，不能把待复核当合格。'])
    from collections import Counter
    for kind,title in [('component','元器件'),('pcb','PCB')]:
        counts=Counter(r['status'] for r in items if r['kind']==kind)
        log.append([title+'总项数',sum(counts.values())])
        for status,count in counts.items():log.append([title+'：'+LABELS[status],count])
    audit_header=log.max_row+1;log.append(['ID','序号','名称','清单型号','实际所见/PCB版本','结果','依据','照片'])
    for r in items:log.append([safe(r.get(k,'')) for k in ('id','no','name','expected','actual')]+[LABELS[r['status']],safe(r.get('reason','')),safe(r.get('image',''))])
    for row in log:
        for c in row:c.alignment=Alignment(wrap_text=True,vertical='top')
    for col,width in zip('ABCDEFGH',[15,12,25,35,45,18,70,45]):log.column_dimensions[col].width=width
    log.freeze_panes='C'+str(audit_header+1);log.auto_filter.ref=f'A{audit_header}:H{max(audit_header,log.max_row)}'
    if positions is not None:
        ps=wb.create_sheet('元器件位置图对比');ps.append(['编号','判定','实际比较内容与覆盖范围','当前资料位置图','实物/当前照片'])
        from template_layout import report_text_chunks,_report_text_lines
        for item in positions:
            chunks=report_text_chunks(item.get('reason',''),70,max_lines=20)
            ps.append([safe(item.get('id','')),safe(item.get('status','')),safe(chunks[0]),'',''])
            row=ps.max_row;ps.row_dimensions[row].height=180
            ps.row_dimensions[row].height=max(180,_report_text_lines(chunks[0],70)*15+10)
            for col,key in [('D','reference'),('E','actual')]:
                p=item.get(key)
                if p:
                    path=Path(p)
                    if not path.is_absolute():path=Path(meta.get('job_dir',''))/path
                    image=XLImage(str(path));scale=min(320/image.width,220/image.height,1)
                    image.width*=scale;image.height*=scale;ps.add_image(image,col+str(row))
            for chunk in chunks[1:]:
                ps.append([safe(item.get('id',''))+'（续）','',safe(chunk),'','']);ps.row_dimensions[ps.max_row].height=_report_text_lines(chunk,70)*15+10
        for col,width in zip('ABCDE',[14,18,75,48,48]):ps.column_dimensions[col].width=width
        for row in ps:
            for c in row:c.alignment=Alignment(wrap_text=True,vertical='top')
        ps.freeze_panes='D2';ps.auto_filter.ref=ps.dimensions
    if selected_sheets is not None:
        wanted=set(selected_sheets)
        if not wanted or not wanted<=set(wb.sheetnames):raise ValueError('导出Sheet选择无效')
        for name in list(wb.sheetnames):
            if name not in wanted:del wb[name]
    dest=Path(destination).expanduser().resolve();dest.parent.mkdir(parents=True,exist_ok=True)
    if dest==source_template(template).resolve():raise ValueError('不能覆盖原通用模板')
    tmp=dest.with_name(dest.stem+'.writing.xlsx');wb.save(tmp);tmp.replace(dest)
    return str(dest)


def write_template_report(destination,items,meta=None,inspector='',phase='',template=None,selected_sheets=None,positions=None):
    """Fill the user's worksheet in place so its established report format stays authoritative."""
    import openpyxl
    from openpyxl.drawing.image import Image as XLImage
    from openpyxl.drawing.spreadsheet_drawing import OneCellAnchor,AnchorMarker
    try:
        from openpyxl.drawing.xdr import XDRPositiveSize2D
    except ImportError:  # openpyxl 2.x compatibility
        from openpyxl.drawing.spreadsheet_drawing import PositiveSize2D as XDRPositiveSize2D
    from openpyxl.styles import Alignment,Border,Font,PatternFill,Side
    from PIL import Image,ImageOps
    from template_manager import inspect_report_template
    from template_layout import _insert_report_continuation

    meta=meta or {};template_path=source_template(template);layout=inspect_report_template(template_path)['layout']
    wb=openpyxl.load_workbook(template_path);ws=wb[layout['main_sheet']]
    headers={};entries={'component':[],'pcb':[]};kind='component';pcb_title=None;explicit_pcb_title=False
    for cells in ws.iter_rows(min_row=1,max_row=ws.max_row,max_col=min(6,ws.max_column)):
        values=[str(c.value or '').strip() for c in cells]
        if any('PCB版本' in value for value in values):kind='pcb';pcb_title=cells[0].row;explicit_pcb_title=True;continue
        if '序号' in values and '元器件名称' in values:kind='component';headers['component']=cells[0].row;continue
        if '序号' in values and 'PCB板' in values:
            kind='pcb';headers['pcb']=cells[0].row
            if pcb_title is None:pcb_title=max(headers.get('component',1),cells[0].row-1)
            continue
        if str(cells[0].value or '').isdigit() and kind in entries:entries[kind].append(cells[0].row)
    if set(headers)!={'component','pcb'} or pcb_title is None or not entries['component'] or not entries['pcb']:
        wb.close();raise ValueError('通用模板缺少可复用的元器件或PCB数据行')

    # Older generic sheets placed a "PCB版本信息" label immediately after the
    # component table.  The approved report separates the two tables with the
    # component unit line, a blank row, then the PCB unit line.
    def capture(row):
        merges=[(m.min_col,m.max_col) for m in ws.merged_cells.ranges if m.min_row==row and m.max_row==row]
        cells=[]
        for col in range(1,7):
            cell=ws.cell(row,col);cells.append({'style':copy.copy(cell._style),'number_format':cell.number_format,
                                                'alignment':copy.copy(cell.alignment),'protection':copy.copy(cell.protection)})
        return {'cells':cells,'height':ws.row_dimensions[row].height,'merges':merges}

    component_proto=capture(entries['component'][-1]);pcb_proto=capture(entries['pcb'][-1])
    def apply_proto(row,proto):
        ws.row_dimensions[row].height=proto['height']
        for col,spec in enumerate(proto['cells'],1):
            cell=ws.cell(row,col);cell._style=copy.copy(spec['style']);cell.number_format=spec['number_format']
            cell.alignment=copy.copy(spec['alignment']);cell.protection=copy.copy(spec['protection'])
        for first,last in proto['merges']:
            ws.merge_cells(start_row=row,end_row=row,start_column=first,end_column=last)

    components=[item for item in items if item['kind']=='component'];pcbs=[item for item in items if item['kind']=='pcb']
    extra=max(0,len(components)-len(entries['component']))
    if extra:
        start=pcb_title;_insert_report_continuation(ws,start,extra)
        for row in range(start,start+extra):apply_proto(row,component_proto)
        entries['component'].extend(range(start,start+extra));pcb_title+=extra;headers['pcb']+=extra
        entries['pcb']=[row+extra for row in entries['pcb']]
    if explicit_pcb_title:
        split=pcb_title;_insert_report_continuation(ws,split,2)
        headers['pcb']+=2;entries['pcb']=[row+2 for row in entries['pcb']];pcb_title+=2
        for row in (split,split+1):
            for col in range(1,7):ws.cell(row,col).value=None
    tail_start=entries['pcb'][-1]+1
    extra=max(0,len(pcbs)-len(entries['pcb']))
    if extra:
        _insert_report_continuation(ws,tail_start,extra)
        for row in range(tail_start,tail_start+extra):apply_proto(row,pcb_proto)
        entries['pcb'].extend(range(tail_start,tail_start+extra))

    active_rows=set(entries['component']+entries['pcb'])
    # A report/template is a style source only.  Never retain any historical
    # component or PCB photo from it; every delivered photo is reinserted below
    # from the current task's actual-photo evidence.
    ws._images=[]
    component_by_row={row:item for item,row in zip(components,entries['component'])}
    image_spans={};skip_image_rows=set()
    for merged in list(ws.merged_cells.ranges):
        if not (merged.min_col<=5<=merged.max_col and merged.min_row<merged.max_row):continue
        group=[component_by_row.get(row) for row in range(merged.min_row,merged.max_row+1)]
        if not group or any(item is None for item in group):continue
        names={str(item.get('name','')).strip() for item in group}
        paths=[]
        for item in group:
            value=item.get('image','');path=Path(value)
            if value and not path.is_absolute():path=Path(meta.get('job_dir',''))/path
            paths.append(path if value else None)
        digests=[]
        for path in paths:
            digests.append(hashlib.sha256(path.read_bytes()).hexdigest() if path and path.is_file() else '')
        shared_passive=names<={'片式电阻','片式电容'} and len(names)==2 and digests[0] and len(set(digests))==1
        if shared_passive:
            image_spans[merged.min_row]=merged.max_row;skip_image_rows.update(range(merged.min_row+1,merged.max_row+1))
        elif any(paths):
            ws.unmerge_cells(str(merged))
    for row in active_rows:
        for col in range(1,7):
            cell=ws.cell(row,col)
            if cell.__class__.__name__!='MergedCell':cell.value=None;cell.comment=None

    for row in ws:
        for cell in row:
            if isinstance(cell.value,str):
                for prefix,key in [('样品名称','sample_name'),('样品型号','model'),('单位名称','supplier')]:
                    if cell.value.startswith(prefix):
                        suffix=''
                        match=re.search(r'(\s+合格\s*)$',cell.value)
                        if match:suffix=match.group(1)
                        cell.value=prefix+'：'+safe(meta.get(key,''))+suffix;break

    # Canonical dimensions and typography come from the supplied complete
    # report, so a stale generic template cannot silently change the layout.
    # Keep the complete-report template widths.  The main-sheet remark is a
    # compact conclusion; full evidence remains in 本次核验记录.
    for col,width in {'A':5.25,'B':20.375,'C':28.625,'D':16.75,'E':61.625,'F':15.0}.items():ws.column_dimensions[col].width=width
    for row,height in {1:34.5,2:16.5,headers['component']:19.5,headers['pcb']:20.1}.items():ws.row_dimensions[row].height=height
    thin=Side(style='thin',color='FF000000');grid=Border(left=thin,right=thin,top=thin,bottom=thin)
    def set_table_style(row,kind,header=False,status='pass'):
        for col in range(1,7):
            cell=ws.cell(row,col)
            if cell.__class__.__name__=='MergedCell':continue
            family='微软雅黑' if kind=='component' else '宋体'
            color='FFC00000' if status not in ('pass','recorded','unused') and col in (1,2,3,4,6) else 'FF000000'
            cell.font=Font(name=family,size=11,bold=False,color=color)
            horizontal='center' if header or col in ((1,2,3,4,5) if kind=='component' else (1,5)) else 'left'
            cell.alignment=Alignment(horizontal=horizontal,vertical=('center' if header or col!=6 else 'top'),wrap_text=True)
            cell.border=grid
    set_table_style(headers['component'],'component',True);set_table_style(headers['pcb'],'pcb',True)
    ws['A1'].font=Font(name='微软雅黑',size=14,bold=True,color='FF000000');ws['A1'].alignment=Alignment(horizontal='center',vertical='center',wrap_text=True)
    supplier=safe(meta.get('supplier',''))
    if explicit_pcb_title:
        ws.cell(pcb_title-2,1).value='单位名称：'+supplier
    ws.cell(pcb_title,1).value='单位名称：'+supplier
    for row in (pcb_title-2,pcb_title):
        if row>0:
            ws.cell(row,1).font=Font(name='宋体',size=11,color='FF000000')
            ws.cell(row,1).alignment=Alignment(horizontal='left',vertical='center')

    streams=[]
    def report_note(item):
        if item.get('status') in ('pass','recorded','unused'):return ''
        reason=str(item.get('reason','')).strip()
        if any(word in reason for word in ('错位','错配','本行照片为','对应图片','照片对应','非FLASH颗粒')):
            return '照片对应或型号证据不足，待复核；详见本次核验记录'
        reason=re.sub(r'(不|不得|不能|未)以?(周边器件|周边|邻近器件|外围|位置|外观)(信息)?(进行)?推断(补全型号)?[，,：:]?','',reason)
        reason=re.sub(r'(按规则)?(判|保留|暂记)?待复核[。.]?','待复核',reason)
        reason=re.sub(r'[；;]{2,}','；',reason).strip('；;，,。 ')
        return (reason or '型号或丝印证据不足，待复核')[:120]
    def note_row_height(value,width=15.0,minimum=121.5):
        units=sum(2 if ord(ch)>255 else 1 for ch in str(value or ''))
        lines=max(1,math.ceil(units/max(18,int(width*1.65))))
        return min(300,max(minimum,lines*16+12))
    def place(item,row):
        if item['kind']=='pcb':values=[item.get('no',''),item.get('name',''),item.get('actual',''),None,None,None]
        else:values=[item.get('no',''),item.get('name',''),item.get('expected',''),LABELS[item['status']],None,report_note(item)]
        for col,value in enumerate(values,1):
            cell=ws.cell(row,col)
            if cell.__class__.__name__=='MergedCell':
                if value not in (None,''):raise ValueError('模板数据列落在合并单元格内部：'+cell.coordinate)
                continue
            cell.value=safe(value) if value is not None else None;cell.comment=None
        set_table_style(row,item['kind'],False,item.get('status','pass'))
        if item['kind']=='component':
            ws.row_dimensions[row].height=note_row_height(values[5])
        image_path=item.get('image','')
        if not image_path or row in skip_image_rows:return
        path=Path(image_path)
        if not path.is_absolute():path=Path(meta.get('job_dir',''))/path
        if not path.is_file():raise ValueError('报告照片不存在：'+str(path))
        with Image.open(path) as source_image:
            source_image=ImageOps.exif_transpose(source_image).convert('RGB')
            angle=int(item.get('rotation',0))%360
            if angle:
                if angle not in (90,180,270):raise ValueError('只接受记录明确的90度倍数旋转')
                source_image=source_image.rotate(-angle,expand=True)
            stream=io.BytesIO();source_image.save(stream,format='PNG');stream.seek(0);streams.append(stream)
        picture=XLImage(stream)
        width=(ws.column_dimensions['E'].width or 45)*7+5
        span_end=image_spans.get(row,row)
        height=sum(ws.row_dimensions[current].height or (121.5 if item['kind']=='component' else 130.5) for current in range(row,span_end+1))
        base_per_row=121.5 if item['kind']=='component' else 130.5
        photo_height=base_per_row*(span_end-row+1)
        scale=min(max(20,width-12)/picture.width,max(20,photo_height/.75-12)/picture.height,1);picture.width*=scale;picture.height*=scale
        picture.anchor=OneCellAnchor(_from=AnchorMarker(col=4,row=row-1,colOff=int(max(6,(width-picture.width)/2)*9525),
            rowOff=int(max(6,(height/.75-picture.height)/2)*9525)),ext=XDRPositiveSize2D(int(picture.width*9525),int(picture.height*9525)))
        ws.add_image(picture)

    for row in entries['component']:ws.row_dimensions[row].height=121.5
    for row in entries['pcb']:ws.row_dimensions[row].height=130.5
    for item,row in zip(components,entries['component']):place(item,row)
    for item,row in zip(pcbs,entries['pcb']):place(item,row)
    ws.print_area=f'A1:F{ws.max_row}'

    if '本次核验记录' in wb.sheetnames:del wb['本次核验记录']
    log=wb.create_sheet('本次核验记录')
    from collections import Counter
    counts={kind:Counter(item['status'] for item in items if item['kind']==kind) for kind in ('component','pcb')}
    log.merge_cells('A1:H1');log['A1']='本次核验记录'
    audit_header=2;log.append(['ID','序号','名称','清单型号','实际所见/PCB版本','结果','依据','照片'])
    for item in items:
        photo_name=Path(str(item.get('image',''))).name if item.get('image') else ''
        log.append([safe(item.get(key,'')) for key in ('id','no','name','expected','actual')]+[LABELS[item['status']],safe(item.get('reason','')),safe(photo_name)])
    summary_rows=[('报告阶段','最终报告' if '最终' in str(phase) else '草稿'),('检验人',inspector or '未填写'),('日期',today()),
                  ('处理统计',f"首读 {meta.get('initial_read_count','')} 张；错序复查 {meta.get('review_count','')} 项；用时 {meta.get('elapsed_minutes','')} 分钟"),
                  ('元器件',f"总数 {sum(counts['component'].values())}；合格 {counts['component'].get('pass',0)}；待复核 {counts['component'].get('uncertain',0)}；不合格 {counts['component'].get('different',0)}"),
                  ('PCB',f"总数 {sum(counts['pcb'].values())}；已记录 {counts['pcb'].get('recorded',0)}；待复核 {counts['pcb'].get('uncertain',0)}"),
                  ('说明','主表保留清单型号；完整识读、复查依据与照片路径在左侧明细。'+((' '+str(phase)) if len(str(phase))>12 else ''))]
    for index,(label_text,value) in enumerate(summary_rows,1):log.cell(index,10,label_text);log.cell(index,11,value)
    title_fill=PatternFill('solid',fgColor='1F4E78');header_fill=PatternFill('solid',fgColor='D9EAF7')
    log['A1'].font=Font(name='微软雅黑',size=14,bold=True,color='FFFFFFFF');log['A1'].fill=title_fill;log['A1'].alignment=Alignment(horizontal='center',vertical='center')
    for cell in log[audit_header]:cell.font=Font(name='微软雅黑',size=10,bold=True,color='FF000000');cell.fill=header_fill;cell.alignment=Alignment(horizontal='center',vertical='center',wrap_text=True);cell.border=grid
    for row_index,item in enumerate(items,audit_header+1):
        status=item.get('status','');fill=None;color='FF000000'
        if status in ('different','error'):fill=PatternFill('solid',fgColor='FFF2F2');color='FFC00000'
        elif status in ('uncertain','missing'):fill=PatternFill('solid',fgColor='FFFFF2CC');color='FFC65911'
        for cell in log[row_index]:
            cell.font=Font(name='微软雅黑',size=10,color=color);cell.alignment=Alignment(wrap_text=True,vertical='center');cell.border=grid
            if fill:cell.fill=fill
        log.row_dimensions[row_index].height=54
    for row in range(1,len(summary_rows)+1):
        log.cell(row,10).font=Font(name='微软雅黑',size=10,bold=True,color='FF1F1F1F');log.cell(row,11).font=Font(name='微软雅黑',size=10,color='FF1F1F1F')
        log.cell(row,10).fill=header_fill;log.cell(row,10).alignment=Alignment(vertical='center');log.cell(row,11).alignment=Alignment(wrap_text=True,vertical='center')
    for col,width in zip('ABCDEFGH',[12,8,18,22,30,12,42,22]):log.column_dimensions[col].width=width
    log.column_dimensions['I'].width=3;log.column_dimensions['J'].width=14;log.column_dimensions['K'].width=48
    log.row_dimensions[1].height=28;log.row_dimensions[2].height=30
    log.freeze_panes='D3';log.auto_filter.ref=f'A{audit_header}:H{max(audit_header,log.max_row)}';log.sheet_view.showGridLines=False

    if positions is not None:
        if '元器件位置图对比' in wb.sheetnames:del wb['元器件位置图对比']
        ps=wb.create_sheet('元器件位置图对比');ps.append(['编号','判定','实际比较内容与覆盖范围','当前资料位置图','实物/当前照片'])
        for item in positions:ps.append([safe(item.get('id','')),safe(item.get('status','')),safe(item.get('reason','')),'',''])
    if selected_sheets is not None:
        wanted=set(selected_sheets)
        if not wanted or not wanted<=set(wb.sheetnames):raise ValueError('导出Sheet选择无效')
        for name in list(wb.sheetnames):
            if name not in wanted:del wb[name]
    dest=Path(destination).expanduser().resolve();dest.parent.mkdir(parents=True,exist_ok=True)
    if dest==template_path.resolve():raise ValueError('不能覆盖原通用模板')
    tmp=dest.with_name(dest.stem+'.writing.xlsx');wb.save(tmp);wb.close();tmp.replace(dest);return str(dest)
