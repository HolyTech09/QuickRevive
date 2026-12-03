"""Configuracion comun de las pruebas."""


def pytest_configure(config):
    config.addinivalue_line("markers", "lento: prueba lenta (regresion contra la imagen real de la tarjeta Nikon)")
