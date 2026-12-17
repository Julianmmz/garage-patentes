from app.patentes import distancia, es_valida, formato, mostrar, normalizar, parecidas


def test_formatos():
    assert formato("ABC123") == "vieja"
    assert formato("AB123CD") == "mercosur"
    assert formato("AB12CD") is None
    assert not es_valida("123ABC")


def test_normalizar_corrige_por_posicion():
    assert normalizar("0IL15O") == "OIL150"      # 0 en letra -> O ; O en número -> 0
    assert normalizar("AB 1Z3 CD") == "AB123CD"  # Z en posición de número -> 2
    assert normalizar("A8123CD") == "AB123CD"
    assert normalizar("ab-123-cd") == "AB123CD"


def test_normalizar_no_toca_largos_raros():
    assert normalizar("ABCD") == "ABCD"


def test_mostrar():
    assert mostrar("AB123CD") == "AB 123 CD"
    assert mostrar("ABC123") == "ABC 123"


def test_distancia_pesa_menos_los_parecidos():
    assert distancia("OIL150", "DIL150") == 0.5
    assert distancia("AB123CD", "AB123CX") == 1.0
    assert parecidas("AC310TG", "AC310TC")
    assert not parecidas("AC310TG", "AC310TG")
    assert not parecidas("AB123CD", "KPQ318")
