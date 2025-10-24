from pydantic import BaseModel, Field
from typing import List, Literal, Optional

class SolicitudBinariaChecklist(BaseModel):
    viaje_id: int = Field(..., gt=0)
    transportista_id: int = Field(..., gt=0)
    
    # Nuevo campo: La etapa que se está revisando (ej. 'PRE-SALIDA')
    etapa_checklist: str = Field(..., min_length=2, max_length=50) 
    
    resultados_binarios: List[Literal[0, 1]] = Field(
        ...,
        min_items=1,
        description="Lista de N resultados (1=OK, 0=FALLO/PENDIENTE)."
    )

# Los valores deben coincidir exactamente con los minúsculas definidos en tu CREATE TABLE
TIPO_DESVIO_CHOICES = Literal[
    'retraso', 
    'falla mecánica', 
    'accidente', 
    'clima', 
    'ruta alterada', 
    'falla de revisión', 
    'otro'
]

class DesvioRegistro(BaseModel):
    viaje_id: int = Field(..., gt=0)
    transportista_id: int = Field(..., gt=0)
    
    # Restricción estricta de Pydantic
    tipo_desvio: TIPO_DESVIO_CHOICES
    
    descripcion: str = Field(..., min_length=10, max_length=1024)
    ubicacion: Optional[str] = Field(None, max_length=150)
    
    # Opcional al levantar el desvío; asumimos que la resolución se hará en otro endpoint (PATCH)
    acciones_tomadas: Optional[str] = Field(None, max_length=1024)


class ViajeFinalizado(BaseModel):
    viaje_id: int = Field(..., gt=0, description="ID único del viaje a finalizar.")
    transportista_id: int = Field(..., gt=0, description="ID del transportista que finaliza el viaje.")