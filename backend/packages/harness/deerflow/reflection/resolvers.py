from importlib import import_module

MODULE_TO_PACKAGE_HINTS = {
    "langchain_google_genai": "langchain-google-genai",
    "langchain_anthropic": "langchain-anthropic",
    "langchain_openai": "langchain-openai",
    "langchain_deepseek": "langchain-deepseek",
}


def _build_missing_dependency_hint(module_path: str, err: ImportError) -> str:
    """Build an actionable hint when module import fails."""
    module_root = module_path.split(".", 1)[0]
    missing_module = getattr(err, "name", None) or module_root

    # 偏好提供方包提示已知的集成，即使被过渡依赖
    # e.g. `google` )触发了导入错误。
    package_name = MODULE_TO_PACKAGE_HINTS.get(module_root)
    if package_name is None:
        package_name = MODULE_TO_PACKAGE_HINTS.get(missing_module, missing_module.replace("_", "-"))

    return f"Missing dependency '{missing_module}'. Install it with `uv add {package_name}` (or `pip install {package_name}`), then restart SinopharmClaw."


def resolve_variable[T](
    variable_path: str,
    expected_type: type[T] | tuple[type, ...] | None = None,
) -> T:
    """Resolve a variable from a path.

    Args:
        variable_path: The path to the variable (e.g. "parent_package_name.sub_package_name.module_name:variable_name").
        expected_type: Optional type or tuple of types to validate the resolved variable against.
            If provided, uses isinstance() to check if the variable is an instance of the expected type(s).

    Returns:
        The resolved variable.

    Raises:
        ImportError: If the module path is invalid or the attribute doesn't exist.
        ValueError: If the resolved variable doesn't pass the validation checks.
    """
    try:
        module_path, variable_name = variable_path.rsplit(":", 1)
    except ValueError as err:
        raise ImportError(f"{variable_path} doesn't look like a variable path. Example: parent_package_name.sub_package_name.module_name:variable_name") from err
    # 路径中包含一个完全的冒号。 如果没有此检查， 上面的分
    # 出错误地文件了两个现实的打字: 后继冒号会生成一个空属性
    # 名( “ Module json” 不定义属性/ 类),
    # 外接冒号会留在模块部分， 因为它被报告为缺失的依赖性，
    # 无法使用 `uv add json:loads`。
    # 提示。 这两个都是路径错误， 因此它们都得到了路径格式的信息。
    #
    # 一个领先点是第三个形状:它是相对的导入， import_module
    # 加高 TypeError ("需要""包装"的论据")而不是
    # ImportError,因此捕捉到 ImportError 的
    # 呼叫者——每个提供/扩展/中件装载者——会看到一场无人处理的相撞。
    # 这些道路绝对靠建筑，所以也在这里拒绝。
    #
    # 草地白地和后继点是第四个:它们留在 ImportError
    # 合同内，但降落在缺少依赖的分支，然后广告一
    # 个名为 `json.` 或 `json ` 的发行,
    # ——文本不能工作，并且空间在给出的提示中是隐形的。
    # 一个被点化的模块路径没有，所以同样的格式指导适用。
    # 检查两个部分的内侧(不仅仅是在结尾),因为 `"json:loads"`
    # 和 `"json:attr\n"` 每个部分都隐藏了一面的字型。
    if (
        not module_path
        or not variable_name
        or ":" in module_path
        or module_path.startswith(".")
        or module_path.endswith(".")
        or any(character.isspace() for character in module_path)
        or any(character.isspace() for character in variable_name)
    ):
        raise ImportError(f"{variable_path} doesn't look like a variable path. Example: parent_package_name.sub_package_name.module_name:variable_name")

    try:
        module = import_module(module_path)
    except ImportError as err:
        module_root = module_path.split(".", 1)[0]
        err_name = getattr(err, "name", None)
        if isinstance(err, ModuleNotFoundError) or err_name == module_root:
            hint = _build_missing_dependency_hint(module_path, err)
            raise ImportError(f"Could not import module {module_path}. {hint}") from err
        # 保存原 ImportError 信息为非缺失模块故障。
        raise ImportError(f"Error importing module {module_path}: {err}") from err

    try:
        variable = getattr(module, variable_name)
    except AttributeError as err:
        raise ImportError(f"Module {module_path} does not define a {variable_name} attribute/class") from err

    # 类型验证
    if expected_type is not None:
        if not isinstance(variable, expected_type):
            type_name = expected_type.__name__ if isinstance(expected_type, type) else " or ".join(t.__name__ for t in expected_type)
            raise ValueError(f"{variable_path} is not an instance of {type_name}, got {type(variable).__name__}")

    return variable


def resolve_class[T](class_path: str, base_class: type[T] | None = None) -> type[T]:
    """Resolve a class from a module path and class name.

    Args:
        class_path: The path to the class (e.g. "langchain_openai:ChatOpenAI").
        base_class: The base class to check if the resolved class is a subclass of.

    Returns:
        The resolved class.

    Raises:
        ImportError: If the module path is invalid or the attribute doesn't exist.
        ValueError: If the resolved object is not a class or not a subclass of base_class.
    """
    model_class = resolve_variable(class_path, expected_type=type)

    if not isinstance(model_class, type):
        raise ValueError(f"{class_path} is not a valid class")

    if base_class is not None and not issubclass(model_class, base_class):
        raise ValueError(f"{class_path} is not a subclass of {base_class.__name__}")

    return model_class
