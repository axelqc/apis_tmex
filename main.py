from fastapi import FastAPI, HTTPException, Path, Depends, APIRouter,status
import pandas as pd
from typing import Any
from database import get_db_connection
from models import SolicitudBinariaChecklist, DesvioRegistro, ViajeFinalizado
import ibm_db_dbi 
import traceback
from typing import List

app = FastAPI()

@app.get("/transportista/lookup/{id_transportista}")
async def get_trip_lookup_by_id(
    # FastAPI inyecta la conexión activa y la cerrará después
    conn_dbi: ibm_db_dbi.Connection = Depends(get_db_connection),
    
    id_transportista: int = Path(
        ...,
        title="ID del Transportista",
        ge=1
    )
) -> Any:
    """
    Obtiene el viaje de la tabla VIAJES para un transportista específico.
    """
    try:
        sql_query = f"SELECT * FROM VIAJES WHERE TRANSPORTISTA_ID = {id_transportista}"
        
        df = pd.read_sql(sql_query, conn_dbi)

        if df.empty:
            raise HTTPException(
                status_code=404, 
                detail=f"No se encontraron registros para el transportista con ID: {id_transportista}"
            )
            
        return df.to_dict(orient='records')

    except Exception as e:
        print(f"Error en consulta DB: {e}")
        raise HTTPException(status_code=500, detail="Error al procesar la consulta de base de datos.")


# Variables de configuración
CHECKLIST_REF_TABLE = "CHECKLIST_ITEMS_REF"
TARGET_TABLE = "CHECKLISTS" 
ETAPA_A_ESTADO_REQUERIDO = {
    "PRE-SALIDA": "planeado", 
    "EN-RUTA": "en curso",
    "POST-VIAJE": "en curso",
    "RECEPCION": "completado"
}
@app.post("/checklist_binario/")
async def procesar_checklist_binario(
    data: SolicitudBinariaChecklist,
    conn_dbi: ibm_db_dbi.Connection = Depends(get_db_connection)
):
    cursor = None
    etapa_input = data.etapa_checklist.upper()
    etapa_estado_requerido = ETAPA_A_ESTADO_REQUERIDO.get(etapa_input)
    
    if not etapa_estado_requerido:
         raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Etapa de checklist '{data.etapa_checklist}' no reconocida o no mapeada."
        )

    try:
        # 1. VERIFICACIÓN DE VIAJE_ID Y STATUS (404 / 409)
        sql_check_viaje = f"SELECT estado_viaje FROM VIAJES WHERE VIAJE_ID = {data.viaje_id};"
        df_check = pd.read_sql(sql_check_viaje, conn_dbi)

        if df_check.empty:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, 
                                detail=f"El Viaje ID {data.viaje_id} no fue encontrado.")
        
        sql_check_transportista = f"SELECT TRANSPORTISTA_ID FROM VIAJES WHERE VIAJE_ID = {data.viaje_id};"
        df_check_trans = pd.read_sql(sql_check_transportista, conn_dbi)
        if df_check_trans.iloc[0]['TRANSPORTISTA_ID'] != data.transportista_id:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, 
                                detail=f"El Transportista ID {data.transportista_id} no coincide.")
        
        viaje_estado_actual = df_check.iloc[0]['ESTADO_VIAJE']
        
        if viaje_estado_actual != etapa_estado_requerido:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"El Viaje ID {data.viaje_id} está en ESTADO '{viaje_estado_actual}'. Se requiere el ESTADO '{etapa_estado_requerido}' para la etapa '{etapa_input}'."
            )
        
        # 2. RECUPERAR N ÍTEMS ESPECÍFICOS Y VALIDAR LONGITUD (404 / 400)
        sql_ref_full = f"""
        SELECT DESCRIPCION_ITEM, ES_OBLIGATORIO 
        FROM {CHECKLIST_REF_TABLE} 
        WHERE ETAPA = '{etapa_input}' 
        ORDER BY ORDEN ASC, CHECKLIST_ITEM_ID ASC
        """
        df_ref_full = pd.read_sql(sql_ref_full, conn_dbi)
        
        if df_ref_full.empty:
             raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, 
                detail=f"No se encontraron ítems de checklist configurados para la etapa '{etapa_input}'."
            )

        if len(data.resultados_binarios) != len(df_ref_full):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Para la etapa '{etapa_input}', se esperaban {len(df_ref_full)} resultados binarios, pero se recibieron {len(data.resultados_binarios)}."
            )
            
        # 3. VALIDACIÓN DE REGLA DE NEGOCIO: Obligatorio=1 y Resultado=0 (400)
        for i, (idx, row) in enumerate(df_ref_full.iterrows()):
            resultado_binario = data.resultados_binarios[i]
            
            if row['ES_OBLIGATORIO'] == 1 and resultado_binario == 0:
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail=f"Fallo de Regla de Negocio: El ítem obligatorio '{row['DESCRIPCION_ITEM']}' tiene resultado '0' (FALLO). Ningún registro será guardado."
                )

        # 4. INICIAR TRANSACCIÓN Y PROCESAR INSERCIÓN
        conn_dbi.set_autocommit(False)
        cursor = conn_dbi.cursor()
        
        sql_insert = f"""
        INSERT INTO {TARGET_TABLE} 
        (VIAJE_ID, TRANSPORTISTA_ID, ETAPA, ITEM, RESULTADO, OBSERVACIONES) 
        VALUES (?, ?, ?, ?, ?, ?)
        """

        for i, (idx, row) in enumerate(df_ref_full.iterrows()):
            resultado_binario = data.resultados_binarios[i]
            resultado_str = 'OK' if resultado_binario == 1 else 'FALLO'
            observaciones_str = 'Completado.' if resultado_binario == 1 else 'No OK.'

            params = (
                data.viaje_id,
                data.transportista_id,
                etapa_input.lower(), 
                row['DESCRIPCION_ITEM'],
                resultado_str,
                observaciones_str
            )
            cursor.execute(sql_insert, params)

        sql_update_viaje = "UPDATE VIAJES SET estado_viaje = 'en curso' WHERE viaje_id = ?"
        
        # ACTUALIZAR DB VIAJE
        cursor.execute(sql_update_viaje, (data.viaje_id,))

        # COMMIT, ÉXITO
        conn_dbi.commit()
        
        return {"message": f"Éxito: Se guardaron {len(data.resultados_binarios)} registros de checklist para la etapa {etapa_input} de forma atómica."}

    except HTTPException:
        raise
    except Exception as e:
        # FALLO TÉCNICO: ROLLBACK y 500
        if conn_dbi:
            conn_dbi.rollback()
            
        print(f"Error durante la inserción de checklist: {traceback.print_exc()}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, 
            detail=f"Fallo técnico en la DB. La operación ha sido completamente revertida (ROLLBACK). {params}"
        )
    finally:
        if cursor:
            cursor.close()



@app.post("/desvios/registrar/")
async def registrar_desvio(
    data: DesvioRegistro,
    conn_dbi: ibm_db_dbi.Connection = Depends(get_db_connection)
):
    """
    Registra un nuevo desvío para un viaje existente.
    """
    cursor = None
    
    try:
        # 1. VERIFICACIÓN DE EXISTENCIA DEL VIAJE_ID (404)
        sql_check_viaje = f"SELECT * FROM VIAJES WHERE VIAJE_ID = {data.viaje_id};"
        df_check = pd.read_sql(sql_check_viaje, conn_dbi)

        if df_check.empty:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, 
                detail=f"El Viaje ID {data.viaje_id} no fue encontrado."
            )
        
        if df_check.iloc[0]['ESTADO_VIAJE'] != "en curso":
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND, 
                detail=f"El Viaje ID {data.viaje_id} no se encuentra en curso."
            )
        
        
        # 2. INICIAR TRANSACCIÓN E INSERCIÓN
        conn_dbi.set_autocommit(False)
        cursor = conn_dbi.cursor()
        
        # El INSERT omite desvio_id, hora_evento (DB genera), y resuelto (DB usa DEFAULT 0)
        sql_insert = """
        INSERT INTO DESVIOS 
        (VIAJE_ID, TRANSPORTISTA_ID, TIPO_DESVIO, DESCRIPCION, UBICACION, ACCIONES_TOMADAS) 
        VALUES (?, ?, ?, ?, ?, ?)
        """

        params = (
            data.viaje_id,
            data.transportista_id,
            data.tipo_desvio,
            data.descripcion,
            data.ubicacion,
            data.acciones_tomadas,
        )
        
        cursor.execute(sql_insert, params)

        sql_update_viaje = "UPDATE VIAJES SET estado_viaje = 'retrasado' WHERE viaje_id = ?"
        
        # ACTUALIZAR DB VIAJE
        cursor.execute(sql_update_viaje, (data.viaje_id,))

        # 3. ÉXITO: COMMIT
        conn_dbi.commit()
        
        return {"message": f"Desvío '{data.tipo_desvio}' registrado con éxito para el Viaje ID {data.viaje_id}."}

    except HTTPException:
        # Re-lanza errores 4xx
        raise
    except Exception as e:
        # FALLO TÉCNICO: ROLLBACK y 500
        if conn_dbi:
            conn_dbi.rollback()
            
        print(f"Error durante el registro de desvío: {traceback.print_exc()}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, 
            detail="Fallo técnico en la DB. El registro de desvío ha sido revertido (ROLLBACK)."
        )
    finally:
        if cursor:
            cursor.close()




@app.post("/viajes/finalizar/")
async def finalizar_viaje(
    data: ViajeFinalizado,
    conn_dbi: ibm_db_dbi.Connection = Depends(get_db_connection)
):
    """
    Actualiza el estado de un viaje de 'en curso' O 'retrasado' a 'completado' y registra la fecha_fin_real.
    """
    cursor = None
    TARGET_STATUS = 'completado'
    # Ahora aceptamos una lista de estados previos válidos
    VALID_PREV_STATUSES: List[str] = ['en curso', 'retrasado'] 

    try:
        conn_dbi.set_autocommit(False)
        cursor = conn_dbi.cursor()

        # 1. VERIFICAR EXISTENCIA Y ESTADO REQUERIDO
        sql_check = f"SELECT estado_viaje FROM VIAJES WHERE VIAJE_ID = {data.viaje_id}"
        df_check = pd.read_sql(sql_check, conn_dbi)

        if df_check.empty:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, 
                                detail=f"El Viaje ID {data.viaje_id} no fue encontrado.")
        
        current_status = df_check.iloc[0]['ESTADO_VIAJE'].lower()

        # Validación: El estado actual debe estar en la lista de estados válidos
        if current_status not in VALID_PREV_STATUSES:
             valid_statuses_str = " o ".join([f"'{s}'" for s in VALID_PREV_STATUSES])
             raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=f"El Viaje ID {data.viaje_id} está en ESTADO '{current_status}'. Solo se puede finalizar cuando está {valid_statuses_str}."
            )

        # 2. ACTUALIZAR ESTADO Y FECHA DE FIN REAL
        sql_update = f"""
        UPDATE VIAJES 
        SET estado_viaje = '{TARGET_STATUS}', 
            fecha_fin_real = CURRENT TIMESTAMP 
        WHERE viaje_id = ?
        """
        
        cursor.execute(sql_update, (data.viaje_id,))
        
        # 3. COMMIT y éxito
        conn_dbi.commit()
        
        return {"message": f"Viaje ID {data.viaje_id} finalizado, estado actualizado a '{TARGET_STATUS}', y fecha de fin registrada."}

    except HTTPException:
        # Re-lanza errores 4xx
        raise
    except Exception as e:
        # FALLO TÉCNICO: ROLLBACK y 500
        if conn_dbi:
            conn_dbi.rollback()
        print(f"Error al finalizar el viaje: {e}")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR, 
            detail="Fallo técnico. La operación de finalización fue revertida (ROLLBACK)."
        )
    finally:
        if cursor:
            cursor.close()