from pathlib import Path

from langchain_core.prompts import PromptTemplate


def load_prompt_template(prompt_template_nam: str) -> str:
    """
    根据模版引擎的名字
    :param prompt_template_nam:
    :return:
    """

    file_path = Path(__file__).resolve().parents[0] / "jinja2" / f"{prompt_template_nam}.jinja2"

    return file_path.read_text(encoding="utf-8")


if __name__ == '__main__':

    res = load_prompt_template("clarify_respond")

    temp = PromptTemplate(template = res,template_format= "jinja2")
    # {{变量名}}
    # result = temp.invoke({"available_flows_json":"123456789"})
    #
    # print(result)
    print(temp)
