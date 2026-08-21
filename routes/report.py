from flask import Blueprint, render_template, request, jsonify, Response
import reports_store
from db import _connect
reports_bp = Blueprint('reports', __name__, template_folder='templates')

@reports_bp.route('/dashboard')
def dashboard_page():
    return render_template('reports/index.html')

@reports_bp.route('/json/api', methods=['GET'])
def get_reports():
    stage = request.args.get('stage')  # 'rotation' / 'crop' / 'autofill' / None
    # No 'limit' param -> fetch everything. Pass limit=N explicitly to cap it.
    limit = request.args.get('limit', default=None, type=int)

    rows = reports_store.list_reports(stage=stage, limit=limit)

    for row in rows:
        row.setdefault('stage', row.get('stage') or row.get('kind'))

        started = row.get('started_at')
        finished = row.get('completed_at')
        if started and finished:
            row['elapsed_seconds'] = (finished - started).total_seconds() \
                if hasattr(finished, 'timestamp') else finished - started
        else:
            row['elapsed_seconds'] = row.get('elapsed_seconds')

    return jsonify({
        'count': len(rows),
        'stage': stage,
        'results': rows,
    })


@reports_bp.route('/reports.csv/api', methods=['GET'])
def get_reports_csv():
    stage = request.args.get('stage')
    limit = request.args.get('limit', default=None, type=int)

    rows = reports_store.list_reports(stage=stage, limit=limit)
    csv_data = reports_store.to_csv(rows)

    return Response(
        csv_data,
        mimetype='text/csv',
        headers={'Content-Disposition': 'attachment; filename=reports.csv'}
    )

from flask import jsonify
from utils.state import STAGE_DB_CREDS

@reports_bp.route("/status/api", methods=['GET'])
def get_error_batches():
    try:
        server = request.args.get('server')
        driver = request.args.get('driver')
        database = request.args.get('database')
        uid = request.args.get('uid')
        pwd = request.args.get('pwd')

        if not server or not database or not uid:
            creds = STAGE_DB_CREDS.get('crop') or STAGE_DB_CREDS.get('autofill') or STAGE_DB_CREDS.get('rotation')
            if creds:
                server = server or creds.get('server')
                driver = driver or creds.get('driver')
                database = database or creds.get('database')
                uid = uid or creds.get('uid')
                pwd = pwd if pwd is not None else creds.get('pwd', '')

        if not server:
            server = "192.168.1.12"
            driver = driver or "ODBC Driver 17 for SQL Server"
            uid = uid or "st"
            pwd = pwd if pwd is not None else "@Server2018"
            database = database or "SF_DOCUMENTS"
        elif not driver:
            driver = "ODBC Driver 17 for SQL Server"

        conn = _connect(
            server=server,
            driver=driver,
            uid=uid,
            pwd=pwd,
            database=database
        )
        
        cursor = conn.cursor()
        
        query = """
            SELECT * 
            FROM batchtable 
            WHERE Status IN (26, 20 , 23);
        """
        cursor.execute(query)
        
        columns = [column[0] for column in cursor.description]
        rows = cursor.fetchall()
        
        data = []
        for row in rows:
            row_dict = {}
            for col, val in zip(columns, row):
                if isinstance(val, bytes):
                    row_dict[col] = val.hex()
                else:
                    row_dict[col] = val
            data.append(row_dict)
        
        conn.close()
        
        return jsonify({
            "status": "success",
            "count": len(data),
            "data": data
        }), 200

    except Exception as e:
        return jsonify({
            "status": "error",
            "message": str(e),
            "data": []
        }), 200