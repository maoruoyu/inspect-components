"""Report fitting routines retained from the user's P21 software."""

import copy
import unicodedata
from openpyxl.styles import Alignment

def report_text_chunks(text,capacity,max_lines=23):
    text=str(text or '');chunks=[];part='';line=1;units=0
    for char in text:
        width=2 if unicodedata.east_asian_width(char) in ('W','F') else 1
        if char=='\n':next_line=line+1;next_units=0
        elif units+width>capacity:next_line=line+1;next_units=width
        else:next_line=line;next_units=units+width
        if next_line>max_lines and part:
            chunks.append(part);part='';line=1;units=0;next_line=1;next_units=0 if char=='\n' else width
        part+=char;line=next_line;units=next_units
    chunks.append(part);return chunks

def _report_text_lines(text,capacity):
    lines=1;units=0
    for char in str(text or ''):
        if char=='\n':lines+=1;units=0;continue
        width=2 if unicodedata.east_asian_width(char) in ('W','F') else 1
        if units+width>capacity:lines+=1;units=width
        else:units+=width
    return lines

def _insert_report_continuation(ws,start,count):
    from openpyxl.utils.cell import range_boundaries
    merges=[range_boundaries(str(value)) for value in ws.merged_cells.ranges]
    for value in list(ws.merged_cells.ranges):ws.unmerge_cells(str(value))
    for old in sorted([i for i in ws.row_dimensions if i>=start],reverse=True):
        dimension=copy.copy(ws.row_dimensions[old]);del ws.row_dimensions[old];dimension.index=old+count;ws.row_dimensions[old+count]=dimension
    ws.insert_rows(start,count)
    for c1,r1,c2,r2 in merges:
        ws.merge_cells(start_row=r1+count if r1>=start else r1,end_row=r2+count if r2>=start else r2,start_column=c1,end_column=c2)
    for image in ws._images:
        if image.anchor._from.row>=start-1:image.anchor._from.row+=count

def fit_main_report(ws,record_rows):
    from openpyxl.utils import get_column_letter
    def capacity(cell):
        width=ws.column_dimensions[get_column_letter(cell.column)].width or 13
        merge=next((r for r in ws.merged_cells.ranges if r.min_row==cell.row and r.min_col==cell.column),None)
        if merge:width=sum(ws.column_dimensions[get_column_letter(i)].width or 13 for i in range(merge.min_col,merge.max_col+1))
        return max(5,int((width*7-8)/((cell.font.sz or 11)/.75*.52)))
    for target in sorted(record_rows,reverse=True):
        groups={col:report_text_chunks(ws.cell(target,col).value,capacity(ws.cell(target,col))) for col in (1,2,3,4,6)}
        count=max(map(len,groups.values()))
        if count<=1:continue
        _insert_report_continuation(ws,target+1,count-1)
        for offset in range(count):
            for col in range(1,7):
                source=ws.cell(target,col);cell=ws.cell(target+offset,col)
                if offset:cell._style=copy.copy(source._style)
                if col in groups:cell.value=groups[col][offset] if offset<len(groups[col]) else None
    for cells in ws:
        height=20
        for cell in cells[:6]:
            if cell.value is None or cell.__class__.__name__=='MergedCell':continue
            cell.alignment=Alignment(vertical='center',wrap_text=True)
            height=max(height,_report_text_lines(cell.value,capacity(cell))*((cell.font.sz or 11)*1.4)+10)
        pictures=[im for im in ws._images if im.anchor._from.row==cells[0].row-1]
        for image in pictures:height=max(height,(image.anchor.ext.cy/9525+12)*.75)
        ws.row_dimensions[cells[0].row].height=min(409.5,height)
        for image in pictures:image.anchor._from.rowOff=int(max(6,(height/.75-image.anchor.ext.cy/9525)/2)*9525)
    ws.print_area=f'A1:F{ws.max_row}'
