"""Regenerate library.xls using the test-only writer xlwt==1.3.0."""
from datetime import datetime
from pathlib import Path
import xlwt

book = xlwt.Workbook()
sheet = book.add_sheet('Compounds')
for column, title in enumerate(['SMILES', 'Enamine_ID', 'Price', 'Received']):
    sheet.write(0, column, title)
sheet.write(1, 0, 'CCO')
sheet.write(1, 1, '000123')
sheet.write(1, 2, 1.5)
sheet.write(1, 3, datetime(2026, 12, 9), xlwt.easyxf(num_format_str='YYYY-MM-DD'))
sheet.write(2, 0, 'OCC')
sheet.write(2, 1, 124, xlwt.easyxf(num_format_str='000000'))
sheet.write(3, 0, 'not-smiles')
sheet.write(3, 1, 'BAD')
other = book.add_sheet('Custom')
for row, values in enumerate([['Compound', 'Catalog'], ['C[C@H](O)F', 'CH1'], ['C[C@@H](O)F', 'CH2']]):
    for column, value in enumerate(values):
        other.write(row, column, value)
book.save(str(Path(__file__).with_name('library.xls')))
